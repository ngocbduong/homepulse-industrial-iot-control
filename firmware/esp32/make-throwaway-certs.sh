#!/usr/bin/env bash
# Certificates that exist only so the firmware links (in CI, or before you have real ones).
# They are signed by a key that is deleted at once: no broker trusts them.
set -euo pipefail
out="$(dirname "$0")/main/certs"
tmp="$(mktemp -d)"
openssl ecparam -name prime256v1 -genkey -noout -out "$tmp/ca.key"
openssl req -x509 -new -key "$tmp/ca.key" -sha256 -days 1 -subj "/CN=HomePulse throwaway CA" -out "$out/ca.crt"
openssl ecparam -name prime256v1 -genkey -noout -out "$out/client.key"
openssl req -new -key "$out/client.key" -subj "/CN=throwaway-device" -out "$tmp/client.csr"
openssl x509 -req -in "$tmp/client.csr" -CA "$out/ca.crt" -CAkey "$tmp/ca.key" -CAcreateserial -days 1 -sha256 -out "$out/client.crt" 2>/dev/null
rm -rf "$tmp"
echo "throwaway certificates written to $out"
