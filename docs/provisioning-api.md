# Provisioning API

Sets credential files, environment variables and the box's SSH key over HTTP, even
before the first sign-in.
[terraform-provider-opsbox](https://github.com/jarrodruggiero/terraform-provider-opsbox)
drives it from Terraform.

## Turn it on

1. Put a random token in a file only the opsbox user can read. In the box's shell:

   ```sh
   (umask 077; openssl rand -hex 32 > ~/.config/opsbox/api-token)
   ```

   A read-only secret mount works too. The token is 43 to 256 letters, digits or
   `-._~+/`, with up to two `=` at the end, and not one character repeated.

2. Name the file in `config.yaml`, then restart the container:

   ```yaml
   manager:
     hosts: [opsbox.example.com]
   api:
     token_file: /home/opsbox/.config/opsbox/api-token
     trusted_tls_proxy: [192.0.2.10, 192.0.2.11]
   ```

3. Unless you call it from the box's own loopback, put HTTPS in front.
   `trusted_tls_proxy` is the proxy's address as opsbox sees it. The proxy must
   overwrite `X-Forwarded-Proto` with `https` for requests served over TLS, and the
   plain HTTP behind it must stay private.

List each address of an ingress that runs on several nodes. Ranges aren't accepted,
because anything in one could claim it came over HTTPS. A node's address also covers
whatever else on that node reaches opsbox from it, such as other pods.

**The token is an administrator credential:** it can replace the credentials future
sessions use, and signing out of the page or a provider doesn't revoke it. To rotate
it without a restart, mount the secret's directory and replace the file atomically.

## Use it

```sh
curl -fsS -X PUT -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/octet-stream' --data-binary @kubeconfig \
  https://opsbox.example.com/api/v1/files/.kube/config
```

| Resource | URL | PUT body | GET and PUT response |
| --- | --- | --- | --- |
| File | `/api/v1/files/<path>` | Raw bytes, `application/octet-stream` | `path`, `size`, `revision` |
| Environment variable | `/api/v1/environment/<name>` | JSON: `{"value":"Australia/Melbourne","hidden":false}` | `name`, `hidden`, `revision` |
| SSH key | `/api/v1/ssh-key` | Empty | `public_key`, `fingerprint` |
| Upload limit | `/api/v1/limits` | GET only | `max_file_size_bytes` |

- **Files** are `.kube/config`, `.talos/config`,
  `.terraform.d/credentials.tfrc.json` and `.config/local-llm/key`, stored with mode
  `0600`. Use static Kubernetes credentials and Terraform token entries. Upload
  anything else on the manager page.
- **Environment variables** follow [the page's rules](manager.md#keys-and-settings):
  the same names are refused, and a hidden one stays hidden until it's deleted.
  Changes apply the next time a provider or shell starts.
- **The SSH key** is created (Ed25519) only when the box has none. Its private half
  is never returned.
- **`revision`** is opaque. It shows that a value changed without revealing it.
- **Status codes:** GET gives `404` for something missing, PUT is safe to retry,
  DELETE gives `204` even if there was nothing to delete, and a file over the
  [upload limit](configuration.md#settings) gives `413`.
