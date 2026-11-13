# This device's identity

The build embeds three files from this folder into the firmware image:

| File | What it is |
|---|---|
| `ca.crt` | The certificate authority of your HomePulse installation. The only authority the device trusts |
| `client.crt` | This device's certificate. Its common name must equal the device id |
| `client.key` | This device's private key |

They are **not** in the repository (see `.gitignore`), and each device gets its own.

To get real ones from the Docker stack, after adding the device id to the `certs` service in
`docker-compose.yml`:

```
docker compose cp control-plane:/certs/ca.crt main/certs/ca.crt        # any service that mounts ca.crt
docker compose run --rm --entrypoint sh certs -c "cat /certs/<device-id>/client.crt" > main/certs/client.crt
docker compose run --rm --entrypoint sh certs -c "cat /certs/<device-id>/client.key" > main/certs/client.key
```

These commands are untested against a real board. `./make-throwaway-certs.sh` writes placeholders that let
the firmware compile and that no broker accepts.

On a product the key would not sit in plain flash: enable flash encryption and secure boot, or keep the key
in a secure element.
