# Security

## Credentials

Keep all API keys, cookies, SSH keys, certificates, Android signing files, and
machine-specific configuration outside Git. Use `.env.example` as the template
for local settings.

The historical CutPilot 1.0.8 remote APK bundled a deployment-specific SSH
private key. It is not part of this repository. Before publishing this project,
revoke or rotate that historical key on the SSH server and distribute only a
new build that does not contain shared private credentials.

## Network exposure

The default start command binds to `127.0.0.1`. Use LAN mode only on a trusted
network, set a pairing code, and keep Windows Firewall enabled. Public Internet
exposure should use an authenticated HTTPS reverse proxy or a per-user secure
tunnel; do not expose the development server directly.

