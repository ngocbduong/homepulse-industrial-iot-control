#!/bin/sh
# Creates a private certificate authority and one certificate per identity for LOCAL DEVELOPMENT.
# Run by the "certs" service in docker-compose.yml; arguments are the client identities (hub, then device ids).
#
# Layout written to /certs (a Docker volume):
#   ca/ca.key            the CA's private key. Whoever holds it can mint any identity. Nothing mounts this folder.
#   broker/              ca.crt  server.crt  server.key     (owned by the mosquitto user, uid 1883)
#   <identity>/          ca.crt  client.crt  client.key     (owned by the service user, uid 10001)
# Each container mounts only its own folder, so a compromised device holds exactly one private key: its own.
set -eu

OUT=/certs
if [ -f "$OUT/.complete" ]; then
  echo "certificates already exist; delete the 'certs' volume to issue new ones"
  if openssl x509 -in "$OUT/ca/ca.crt" -noout -text | grep -q "NIST CURVE: P-256"; then
    echo "WARNING: they use P-256, which NIST deprecated in December 2026. New ones use P-384."
  fi
  exit 0
fi

mkdir -p "$OUT/ca"
chmod 700 "$OUT/ca"
openssl ecparam -name secp384r1 -genkey -noout -out "$OUT/ca/ca.key"
openssl req -x509 -new -key "$OUT/ca/ca.key" -sha384 -days 3650 -subj "/CN=HomePulse Dev CA" -out "$OUT/ca/ca.crt"

# issue <folder> <common name> <file prefix> <owner uid> [extension line]
issue() {
  dir="$OUT/$1"
  mkdir -p "$dir"
  openssl ecparam -name secp384r1 -genkey -noout -out "$dir/$3.key"
  openssl req -new -key "$dir/$3.key" -subj "/CN=$2" -out "$dir/request.csr"
  if [ -n "${5:-}" ]; then
    printf '%s\n' "$5" > "$dir/extensions.cnf"
    openssl x509 -req -in "$dir/request.csr" -CA "$OUT/ca/ca.crt" -CAkey "$OUT/ca/ca.key" -CAcreateserial \
      -days 365 -sha384 -extfile "$dir/extensions.cnf" -out "$dir/$3.crt" 2>/dev/null
    rm "$dir/extensions.cnf"
  else
    openssl x509 -req -in "$dir/request.csr" -CA "$OUT/ca/ca.crt" -CAkey "$OUT/ca/ca.key" -CAcreateserial \
      -days 365 -sha384 -out "$dir/$3.crt" 2>/dev/null
  fi
  rm "$dir/request.csr"
  cp "$OUT/ca/ca.crt" "$dir/ca.crt"
  chmod 600 "$dir/$3.key"
  chmod 500 "$dir"
  chown -R "$4" "$dir"
  echo "issued CN=$2"
}

# The broker's certificate must name the host that clients connect to, or they will refuse it.
issue broker mqtt server 1883 "subjectAltName=DNS:mqtt,DNS:localhost"

# The common name becomes the MQTT username (use_identity_as_username), which the ACL file matches on.
for identity in "$@"; do
  issue "$identity" "$identity" client 10001
done

touch "$OUT/.complete"
echo "done: $(($# + 1)) certificates"
