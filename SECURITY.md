# Security Policy

## Supported version

Security fixes are applied to the latest commit on the default branch. Older
releases should be upgraded before a report is evaluated.

## Reporting a vulnerability

Please use GitHub's private security-advisory reporting flow for this
repository. Do not open a public issue containing an exploit, malicious sample,
token, host path, or other sensitive information.

Include the affected commit, deployment mode, reproduction steps, impact, and
any suggested mitigation. Maintainers should acknowledge a report within seven
days and coordinate disclosure after a fix is available.

## Deployment boundary

The public Web container does not receive the Docker socket. Docker access is
isolated in `pandocr-controller`, which exposes only model lifecycle actions on
an internal network and requires its own token. The controller can do anything
Docker can do on the host, so never publish its port.

All ports are bound to loopback. The model ports have no authentication. To
reach the WebUI from other computers, put a TLS reverse proxy in front of it and
set `PANDOCR_API_TOKEN` and `PANDOCR_CORS_ORIGINS` as described in
[DOCKER_DEPLOY.md](DOCKER_DEPLOY.md).
