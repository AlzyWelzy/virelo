# Getting help

Virelo is free software maintained by volunteers. There is no paid support,
no support contract and no response-time guarantee. Help happens in public
on GitHub, where answers also help the next person.

## Where to ask

| You have | Go to |
| --- | --- |
| A question about installing, configuring or using Virelo | [GitHub Discussions](https://github.com/AlzyWelzy/virelo/discussions) |
| A reproducible bug | [A bug report](https://github.com/AlzyWelzy/virelo/issues/new/choose) |
| An idea or a feature request | [A feature request](https://github.com/AlzyWelzy/virelo/issues/new/choose); for larger ideas, start a discussion first |
| A security vulnerability | **Not a public issue.** Report it privately as described in [SECURITY.md](SECURITY.md). |
| A Code of Conduct concern | See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) |

Before asking, please:

1. Run `./doctor.sh` and read what it says; each problem comes with a
   command to investigate it.
2. Check [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) and the other
   [documentation](README.md#documentation).
3. Check [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md): some features
   are built but not yet verified, and some are only planned
   ([ROADMAP.md](ROADMAP.md)).
4. Search existing issues and discussions.

## What to include in a bug report

- **Version:** the commit you run:
  `git -C /path/to/virelo rev-parse --short HEAD`
- **How you installed:** the `install.sh` flags (without email addresses),
  GPU or CPU mode, and whether you ran `update.sh` since.
- **Host:** distribution and version, CPU, RAM, GPU model and count, NVIDIA
  driver version.
- **`./doctor.sh` output** (or `./doctor.sh --json`), redacted as below.
- **Logs** of the services involved, for example
  `./infrastructure/install/stack.sh logs --tail 100 api worker`, redacted.
- **What you did, what you expected, what happened**, step by step.

### Redact before posting

Everything you post is public. Remove or replace:

- your public hostname and IP addresses (use `virelo.example.org`);
- email addresses and user names (use `user@example.org`);
- anything from `/srv/virelo/config/virelo.env` or `/srv/virelo/secrets/`:
  passwords, `master.key`, `restic.password`, Hugging Face tokens, email
  provider passwords and API keys, Virelo API keys (`vk_…`), session
  cookies, setup or password-reset links.

`doctor.sh` does not print secrets, but its output includes your public URL.
Never attach `virelo.env`, the secrets directory, a backup or a database
dump to an issue. If a maintainer needs something sensitive to diagnose a
problem, they will ask for a private channel.

## Contributing a fix

Fixes for your own problem are very welcome; see
[CONTRIBUTING.md](CONTRIBUTING.md).
