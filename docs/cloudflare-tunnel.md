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
  address, and Virelo uses it for rate limits and the audit log (see
  [Client IP](#client-ip)).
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
buffering responses. It must **append the client's address to
`X-Forwarded-For`** (both examples below do), and Virelo must read it from
there: `VIRELO_CLIENT_IP_SOURCE=x-forwarded-for`, which the installer
chooses when no tunnel runs (see [Client IP](#client-ip)).

Caddy:

```text
virelo.example.com {
    reverse_proxy 127.0.0.1:8080 {
        header_up -CF-Connecting-IP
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
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header CF-Connecting-IP "";
        proxy_buffering off;
        proxy_read_timeout 1h;
    }
}
```

Then run `sudo ./install.sh --public-url https://virelo.example.com` as in
step 4.

## Client IP

Virelo uses the visitor's address for per-address rate limits (sign-in,
sign-up, password reset, webhooks, the model gateway) and in the audit log.
`VIRELO_CLIENT_IP_SOURCE` in `/srv/virelo/config/virelo.env` says where it
comes from:

| Value | Reads | Use it when |
| --- | --- | --- |
| `cloudflare` | `CF-Connecting-IP` (then `X-Real-IP`) | Every request arrives through a Cloudflare tunnel. Cloudflare overwrites the header, so a visitor cannot forge it. |
| `x-forwarded-for` | The right-most `X-Forwarded-For` address that is not a trusted proxy | Another reverse proxy (Caddy, nginx) runs on the host. Also correct behind a Cloudflare tunnel, which appends the visitor's address. |
| `direct` | The address Traefik saw | Clients connect to Traefik with nothing in front (you changed the published port). Behind any proxy every visitor would get the proxy's address. |

The installer chooses `cloudflare` when `cloudflared` runs on the host (as
a process, a service or a container) and `x-forwarded-for` otherwise, each
time it runs, unless you changed the value by hand. Without the setting,
`cloudflare` applies, as in earlier versions. `doctor.sh` warns when the
value does not fit the host: `cloudflare` with no tunnel running would let
anyone who reaches the port forge `CF-Connecting-IP` and dodge the
per-address limits (per-account and per-email limits still apply).

`VIRELO_TRUSTED_PROXIES` (default `127.0.0.0/8,::1/128,172.16.0.0/12`) lists
the proxies whose `X-Forwarded-For` entries are skipped: a proxy on the host
itself, and Docker's networks, where Traefik sees connections to the
published port coming from. Add your proxy's address if it runs elsewhere on
your network. Everything left of the first untrusted address can be forged
by the client and is ignored.

After changing either value, run `./infrastructure/install/stack.sh up -d
api gateway`.
