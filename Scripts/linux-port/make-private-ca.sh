#!/usr/bin/env bash
# Create/reuse a private root CA and a server certificate for the hub's IP (no public domain).
# The CA is added to this Linux host's system trust store so Access's own HTTPS probe works.
# For the iPhone, install the CA (ca.crt or the generated .mobileconfig) and enable full trust.
#
# Defaults: CA CN "MoMo Hub Root CA", CA 10 years, server cert 825 days,
# SAN IP:10.8.1.69. Set MOMO_HOST to another IP/hostname if needed.
set -euo pipefail
DATA_DIR="${MOMO_DATA_DIR:-$HOME/workspace/momo-data}"
DATA_DIR="${DATA_DIR/#\~/$HOME}"
LOG_DIR="$DATA_DIR/runtime/linux-port"
TLS_DIR="${MOMO_CA_DIR:-$LOG_DIR/tls}"
BIND="${MOMO_BIND:-10.8.1.69}"
HOST="${MOMO_HOST:-${MOMO_DOMAIN:-$BIND}}"
CA_DAYS="${MOMO_CA_DAYS:-3650}"
LEAF_DAYS="${MOMO_LEAF_DAYS:-825}"
CA_CN="${MOMO_CA_CN:-MoMo Hub Root CA}"
CA_CRT="$TLS_DIR/ca.crt"
CA_KEY="$TLS_DIR/ca.key"
SERVER_CRT="$TLS_DIR/server.crt"
SERVER_KEY="$TLS_DIR/server.key"
MOBILEPROFILE="$TLS_DIR/momo-hub-ca.mobileconfig"

is_ipv4() { [[ "$1" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; }
if is_ipv4 "$HOST"; then SAN="IP:$HOST"; else SAN="DNS:$HOST"; fi

mkdir -p "$TLS_DIR"
chmod 700 "$TLS_DIR"

need_ca=0
if [ ! -s "$CA_CRT" ] || [ ! -s "$CA_KEY" ] \
   || ! openssl x509 -in "$CA_CRT" -noout -checkend $((30 * 86400)) >/dev/null 2>&1; then
  need_ca=1
fi
if [ "$need_ca" = "1" ]; then
  cat >"$TLS_DIR/ca.cnf" <<EOF
[req]
distinguished_name=dn
x509_extensions=ext
prompt=no
[dn]
CN=$CA_CN
[ext]
basicConstraints=critical,CA:TRUE,pathlen:0
keyUsage=critical,keyCertSign,cRLSign
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid:always
EOF
  openssl req -x509 -newkey rsa:3072 -nodes -days "$CA_DAYS" -sha256 \
    -keyout "$CA_KEY" -out "$CA_CRT" -config "$TLS_DIR/ca.cnf" >/dev/null 2>&1
  chmod 600 "$CA_KEY"
  chmod 644 "$CA_CRT"
  rm -f "$TLS_DIR/ca.srl"
  echo "Generated root CA: $CA_CRT (CN=$CA_CN, ${CA_DAYS} days)"
fi

need_leaf=0
if [ "$need_ca" = "1" ] || [ ! -s "$SERVER_CRT" ] || [ ! -s "$SERVER_KEY" ] \
   || ! openssl x509 -in "$SERVER_CRT" -noout -checkend $((7 * 86400)) >/dev/null 2>&1 \
   || ! openssl verify -CAfile "$CA_CRT" "$SERVER_CRT" >/dev/null 2>&1 \
   || ! openssl x509 -in "$SERVER_CRT" -noout -ext subjectAltName 2>/dev/null | grep -q "$HOST"; then
  need_leaf=1
fi
if [ "$need_leaf" = "1" ]; then
  cat >"$TLS_DIR/server.cnf" <<EOF
[req]
distinguished_name=dn
req_extensions=req_ext
prompt=no
[dn]
CN=$HOST
[req_ext]
basicConstraints=CA:FALSE
subjectAltName=$SAN
extendedKeyUsage=serverAuth
keyUsage=critical,digitalSignature,keyEncipherment
EOF
  openssl req -new -newkey rsa:2048 -nodes -sha256 \
    -keyout "$SERVER_KEY" -out "$TLS_DIR/server.csr" -config "$TLS_DIR/server.cnf" >/dev/null 2>&1
  openssl x509 -req -in "$TLS_DIR/server.csr" -CA "$CA_CRT" -CAkey "$CA_KEY" \
    -CAcreateserial -days "$LEAF_DAYS" -sha256 -out "$SERVER_CRT" \
    -extensions req_ext -extfile "$TLS_DIR/server.cnf" >/dev/null 2>&1
  chmod 600 "$SERVER_KEY"
  chmod 644 "$SERVER_CRT"
  echo "Generated server certificate: $SERVER_CRT (SAN=$SAN, ${LEAF_DAYS} days)"
fi
openssl verify -CAfile "$CA_CRT" "$SERVER_CRT" >/dev/null

# Apple configuration profile for one-tap CA installation on iOS.
python3 - "$CA_CRT" "$MOBILEPROFILE" "$CA_CN" "$HOST" <<'PY'
import base64, hashlib, plistlib, sys, uuid
ca_path, out_path, name, host = sys.argv[1:5]
pem = open(ca_path, "r", encoding="ascii").read()
der = base64.b64decode("".join(line.strip() for line in pem.splitlines() if not line.startswith("-----")))
root_uuid = str(uuid.UUID(hashlib.sha256(der).hexdigest()[:32]))
profile_uuid = str(uuid.uuid5(uuid.UUID(root_uuid), "momo-hub-ca-profile"))
profile = {
    "PayloadContent": [{
        "PayloadCertificate": der,
        "PayloadCertificateFileName": "momo-hub-ca.crt",
        "PayloadDescription": f"{name} for https://{host}",
        "PayloadDisplayName": name,
        "PayloadIdentifier": f"com.momoagent.hub.rootca.{root_uuid}",
        "PayloadType": "com.apple.security.root",
        "PayloadUUID": root_uuid,
        "PayloadVersion": 1,
    }],
    "PayloadDescription": f"Trust the private root CA for https://{host} (MoMo Agent hub)",
    "PayloadDisplayName": name,
    "PayloadIdentifier": "com.momoagent.hub.rootca",
    "PayloadOrganization": "MoMo Agent",
    "PayloadRemovalDisallowed": False,
    "PayloadType": "Configuration",
    "PayloadUUID": profile_uuid,
    "PayloadVersion": 1,
}
with open(out_path, "wb") as handle:
    plistlib.dump(profile, handle, fmt=plistlib.FMT_XML)
PY
chmod 644 "$MOBILEPROFILE"

# Make the host itself (Access's loopback probe) trust this private CA.
TRUST_NAME="${MOMO_TRUST_NAME:-momo-hub-ca.crt}"
if [ "${MOMO_INSTALL_TRUST:-1}" = "1" ]; then
  if sudo -n true 2>/dev/null; then
    if ! sudo -n cmp -s "$CA_CRT" "/usr/local/share/ca-certificates/$TRUST_NAME" 2>/dev/null; then
      sudo -n cp "$CA_CRT" "/usr/local/share/ca-certificates/$TRUST_NAME"
      sudo -n chmod 644 "/usr/local/share/ca-certificates/$TRUST_NAME"
      sudo -n update-ca-certificates >/dev/null
      echo "Installed CA into system trust: /usr/local/share/ca-certificates/$TRUST_NAME"
      echo "Restart Access (Scripts/linux-port/stop-hub.sh && Scripts/linux-port/start-hub.sh) if it is already running."
    else
      echo "CA already installed in system trust: /usr/local/share/ca-certificates/$TRUST_NAME"
    fi
  else
    echo "Could not use sudo -n. Install the CA manually:"
    echo "  sudo cp '$CA_CRT' /usr/local/share/ca-certificates/$TRUST_NAME && sudo update-ca-certificates"
  fi
fi

# Optional: publish the CA / mobileconfig where an existing install page (10.8.1.69:8106) serves files.
if [ -n "${MOMO_INSTALL_SITE_DIR:-}" ] && [ -d "$MOMO_INSTALL_SITE_DIR" ]; then
  install -m 644 "$CA_CRT" "$MOMO_INSTALL_SITE_DIR/momo-hub-ca.crt"
  install -m 644 "$MOBILEPROFILE" "$MOMO_INSTALL_SITE_DIR/momo-hub-ca.mobileconfig"
  echo "Published to install site: $MOMO_INSTALL_SITE_DIR/momo-hub-ca.crt and momo-hub-ca.mobileconfig"
fi

echo "CA certificate:  $CA_CRT"
echo "iPhone profile:  $MOBILEPROFILE"
echo "Server cert:     $SERVER_CRT (SAN $SAN)"
echo "Server key:      $SERVER_KEY"
echo "iPhone: install the profile, then Settings > General > About > Certificate Trust Settings > enable full trust for '$CA_CN'."
