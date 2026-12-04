# Publishing Virelo with a Cloudflare Tunnel

Virelo listens only on `127.0.0.1:8080`. A Cloudflare Tunnel publishes it on
your own domain over HTTPS without opening any inbound port: the
`cloudflared` daemon on the server makes an outbound connection to
Cloudflare, and Cloudflare forwards requests for your hostname through it.

A tunnel is optional. Any reverse proxy on the same machine works too; see
[Other reverse proxies](#other-reverse-proxies).

The examples use `virelo.example.com`. Replace it with your hostname, and
`<TUNNEL-ID>` with your tunnel's ID.

## 1. Install cloudflared

Install `cloudflared` from Cloudflare's package repository for your
distribution, following Cloudflare's documentation. It is not part of
Virelo and `install.sh` does not install it.

## 2. Create the tunnel

Either manage the tunnel from the Cloudflare dashboard (Zero Trust →
Networks → Tunnels) and add a public hostname `virelo.example.com` with
service `http://localhost:8080`, or create a locally managed tunnel:

```sh
cloudflared tunnel login                  # authorise this machine for your domain
cloudflared tunnel create virelo          # prints the tunnel ID and writes its credentials file
cloudflared tunnel route dns virelo virelo.example.com
```

## 3. Configure the ingress (locally managed tunnel)

`/etc/cloudflared/config.yml`:

```yaml
tunnel: <TUNNEL-ID>
credentials-file: /etc/cloudflared/<TUNNEL-ID>.json

ingress:
  # Everything for the Virelo hostname goes to Traefik, which routes by path:
  # /, /api, /admin, /ops/..., /docs/api
  - hostname: virelo.example.com
    service: http://127.0.0.1:8080
  # Anything else is refused.
  - service: http_status:404
```

Copy the credentials file that `tunnel create` wrote into `/etc/cloudflared/`,
check the configuration and run it as a service:

```sh
cloudflared tunnel ingress validate
sudo cloudflared service install
sudo systemctl status cloudflared
```

Do not add separate ingress rules for `/admin` or `/ops`: they are already
protected by Virelo's forward-auth (superadmin + MFA), and Traefik must see
every path.

## 4. Tell Virelo its public URL

The public URL is used in emailed links, for the cross-site request check
and to set the `Secure` flag on the session cookie:

```sh
sudo ./install.sh --public-url https://virelo.example.com
```

Re-running the installer is safe: it keeps your data and settings, stores
the new URL, rebuilds the images and restarts the stack. (Alternatively,
edit `VIRELO_PUBLIC_URL` in `/srv/virelo/config/virelo.env` and run
`./infrastructure/install/stack.sh up`.) Then check:

```sh
./doctor.sh     # the "public-url" check fetches https://virelo.example.com/api/health/live
```

## Notes

- **Streaming.** Chat answers stream over Server-Sent Events. The API sends
  a keep-alive every 15 seconds, which keeps the connection inside
  Cloudflare's idle timeout, and marks the response as not to be buffered.
- **Client IP.** Cloudflare sets `CF-Connecting-IP` to the visitor's
  address, and Virelo uses it for rate limits and the audit log.
- **Cloudflare Access** (optional). You can add an Access policy in front of
  the hostname, or of the `/admin` and `/ops` paths, as an extra layer. It
  does not replace Virelo's own sign-in and MFA.
- **Troubleshooting.** If `doctor.sh` passes locally but the public URL
  fails, check `sudo journalctl -u cloudflared`, that the DNS record for the
  hostname points to this tunnel (`cloudflared tunnel route dns` again, with
  `--overwrite-dns` if an old record exists), and that only one tunnel
  claims the hostname.

## Other reverse proxies

The proxy must run on the same machine (Virelo binds to `127.0.0.1` only),
terminate TLS, and pass requests to `http://127.0.0.1:8080` without
buffering responses. It must also **remove any `CF-Connecting-IP` header
sent by the client and set `X-Real-IP`** to the real client address;
otherwise clients can spoof their IP for rate limiting (see
[security.md](security.md#known-limitations)).

Caddy:

```text
virelo.example.com {
    reverse_proxy 127.0.0.1:8080 {
        header_up -CF-Connecting-IP
        header_up X-Real-IP {remote_host}
        flush_interval -1
    }
}
```

nginx:

```nginx
server {
    listen 443 ssl;
    server_name virelo.example.com;
    # ssl_certificate / ssl_certificate_key ...

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header CF-Connecting-IP "";
        proxy_buffering off;
        proxy_read_timeout 1h;
    }
}
```

Then run `sudo ./install.sh --public-url https://virelo.example.com` as in
step 4.
