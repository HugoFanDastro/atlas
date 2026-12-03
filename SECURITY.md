# Security policy

## Scope

This repository contains the Atlas source code, the schema, the autonomous tests and
public documentation. It does not contain the production database, the mission seed,
snapshots, backups, secrets or internal operations material.

## Reporting a vulnerability

Please do not open a public issue for a security problem. Contact the maintainer
privately through the repository hosting platform (security advisory) or by the
contact address configured on the maintainer's profile. Include:

- affected version or commit;
- a minimal reproduction;
- the impact you believe it has;
- whether any private data could be exposed.

You will receive an acknowledgement as soon as possible. Please allow time for a fix
before public disclosure.

## Supported versions

Atlas is alpha software. Only the latest commit on the default branch is supported.

## Data handling

- Never commit `.env`, keys, tokens, databases, snapshots or backups.
- The public tree is checked by `scripts/scan_public_tree.py`; CI runs the same
  check.
- Report any accidental secret exposure immediately; rotate the secret first, then
  remove it from history with the maintainer's agreement.

## Known limitations

- The project has no hosted service and no public API.
- The public CI does not run the private historical test suite.
- Security controls of the private development repository are separate from this
  public repository.
