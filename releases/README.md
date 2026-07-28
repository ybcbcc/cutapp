# Android release

This directory contains the current public-safe Android controller build.

- `CutPilot-lan-1.0.8.apk`: LAN flavor for connecting directly to a CutPilot
  service on the same trusted network.
- `SHA256SUMS.txt`: checksum generated from that exact APK.

The former remote-flavor APK is intentionally excluded because it embedded a
deployment-specific SSH private key and server identity. Do not copy that APK
or those credentials into this repository.

