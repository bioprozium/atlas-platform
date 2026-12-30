# Asset delivery deployment

The API serves verified objects from private local storage. Keep the API listening on localhost and terminate TLS at the existing Apache virtual host. Keep PostgreSQL revision `0005` and the existing `atlas_app` read-only grants.

## Storage identities and modes

| Directory or file | Owner and group | Mode |
| --- | --- | --- |
| `/srv/atlas/assets`, `sha256`, and two-digit buckets | `atlas-ingest:atlasdelivery` | `2750` |
| Verified `<digest>.glb` | `atlas-ingest:atlasdelivery` | `0440` |
| `.quarantine` | `atlas-ingest`, group immaterial | `0700` permission bits |
| Staged objects | `atlas-ingest` | `0600` during copying and `0400` during validation |

Use a dedicated `atlasdelivery` Linux group. Grant membership to `atlasapi` and to the storage owner `atlas-ingest` where needed for chgrp. Keep `atlasdeploy` and Apache out of this group. Use trusted, non-writable ancestors and grant the API and importer permission to open the ancestors for directory traversal. The current implementation opens directory descriptors read-only and needs read plus execute on the path. For example, `/srv/atlas` can be administrator-owned with mode `0750` and group `atlasdelivery` if the services already using it retain their required access. Review ACLs or service sandbox settings for each identity. The API cannot write to the content tree or traverse quarantine. The group for application code, `atlascode`, is independent.

The importer supports `import INPUT --metadata MANIFEST --delivery-group atlasdelivery` after the directory transition. It also recognizes a setgid storage root owned by `atlasdelivery` as delivery-enabled. It creates directories with the intended owner, group and mode, and sets the verified inode's delivery group and mode before linking it out of private quarantine. Retries verify the existing object's contents and permissions without overwriting it. A private store without this delivery configuration still supports the original `0400` promotion.

## Controlled transition of existing objects

1. Schedule a maintenance window, pause imports and publication, and keep delivery disabled while changing permissions. Verify the mount and filesystem ownership, inventory the live content paths, and record their original permissions. Confirm the expected `atlasdelivery` membership and the effective API service identity.
2. As an authorized operator, check the root and each intended `sha256` directory and bucket with no symlink following. Restrict changes to ingest-owned directories in this layout. Set their group to `atlasdelivery` and mode to `2750`. Keep quarantine private and outside the migration traversal.
3. For verified ingest-owned regular files in the expected digest buckets, check the registered size, content SHA-256, and absence of outside hard links. Apply group `atlasdelivery` and mode `0440` explicitly to the vetted files. Investigate unexpected entries and permissions before continuing. Keep other files and other service roots outside this operation.
4. Configure the API service's `ATLAS_ASSET_STORAGE_ROOT` using the same absolute path and mount as the ingestion registry. An authorized database operator can run `SELECT storage_root FROM atlas.ingestion_storage WHERE singleton;` and compare it with the service configuration. Compare the actual filesystem mount and a verified digest object's device/inode or other mount identity as seen by both services. The database path alone cannot prove that differently sandboxed processes see the same bytes. Keep the canonical table and audit history private.
5. In a controlled service check, confirm that the effective API identity can open a verified published object read-only, cannot write it or create or replace files in the content buckets, and cannot traverse quarantine. Confirm the deployment identity has no asset access. Verify a binary GET's length and digest and a subsequent conditional GET. Verify the API database role still lacks write permissions and cannot read `atlas.ingestion_storage` or `atlas.asset_ingestions`. Resume imports using the delivery group after verifying the transition. [Ingestion guide](../processing/README.md)

## Apache HTTPS integration

On the Atlas Ubuntu 24.04 server, the utility manages the dedicated Atlas HTTP
and HTTPS VirtualHosts. It keeps `atlas-api` on `127.0.0.1:8100`, serves the
frontend from `/var/www/atlas/dist`, and sends only the versioned API to FastAPI.
Apache has no public mapping for `/srv/atlas/assets`. FastAPI controls
publication, byte integrity and conditional responses. The proxy disables
compression and Apache caching for the API without replacing its validators or
cache headers. [Scene manifest and cache contract](../docs/SCENE-MANIFEST.md)

Run the following commands on the server with administrator authorization.

```sh
cd /opt/atlas
sudo python3 deployment/atlas-https.py diagnose
sudo python3 deployment/atlas-https.py plan
sudo python3 deployment/atlas-https.py apply --approve '<plan ID from the reviewed output>'
```

- `diagnose` reports Apache's active VirtualHost sources, enabled sites,
  module status, backup-directory checks and certificate validation. It
  reports errors independently where possible.
- `plan` prints the current Atlas site diff and an approval ID. Review the
  complete diff, including any local directives the generated site would
  replace. Check inherited Apache configuration for additional rewrites,
  filters, aliases or policy, and confirm that unrelated Apache edits are
  complete before the deployment.
- `apply` recomputes the plan under a lock and checks the approval ID. It backs up
  the previous Atlas config, validates syntax and the Apache vhost map,
  gracefully reloads, then checks Atlas TLS, health, redirects, ACME routing
  and denied paths through loopback. If a step fails after installation, it
  restores the old site files and reloads them if a reload was attempted.
  A matching configuration runs the loopback checks without a second reload.

The utility expects Apache's Ubuntu layout with a dedicated `*:80` Atlas
vhost enabled by a symlink from `sites-enabled` to `sites-available`. An
existing dedicated Atlas `*:443` site is inspected and reused in place.
If Apache has no Atlas HTTPS vhost, the plan adds `zz-atlas-https.conf`.
Multiple matching vhosts, shared files, aliases, disabled competing sites,
and unexpected file layouts require administrator review before apply.
Keep the BioProzium and GenomeSet configurations out of this change. Use
`diagnose` to identify missing modules. Enable the required modules separately
under change control and recheck all sites. The filesystem must already
contain the frontend and the ACME challenge directory under
`/var/lib/atlas-acme/.well-known/acme-challenge`.

### Certificate and backups

The utility validates the hostname, dates, trust chain and key pair. It
uses the certificate paths in the enabled Atlas TLS site, or defaults to
`/etc/letsencrypt/live/sci3datlas.bioprozium.org/{fullchain,privkey}.pem`.
For a different valid lineage, supply the same explicit paths in all modes.

```sh
sudo python3 deployment/atlas-https.py plan \
  --cert /path/to/fullchain.pem --key /path/to/privkey.pem
sudo python3 deployment/atlas-https.py apply \
  --cert /path/to/fullchain.pem --key /path/to/privkey.pem \
  --approve '<plan ID from the reviewed output>'
```

For Certbot-managed certificates, check `sudo certbot certificates` for an
existing lineage. If there is no valid certificate or renewal is necessary,
confirm the existing HTTP challenge route first. With administrator
authorization, use Certbot's webroot mode to provision the certificate
separately and keep the existing lineage and renewal configuration where
applicable.

```sh
sudo certbot certonly --webroot -w /var/lib/atlas-acme -d sci3datlas.bioprozium.org
```

Keep renewal on the same ACME webroot and use an administrator-managed
deploy hook that runs `apache2ctl configtest` before reloading Apache.
Review the existing renewal policy before running any renewal command.

Each changed deployment creates a private directory under
`/var/backups/atlas` with copies of the previous files and
`manifest.json`. The manifest records files to restore and new file or link
paths to remove if manual recovery is required. If the process was
forcibly stopped, inspect the current files and manifest first. Restore
prior file contents, ownership and permissions, remove only entries created
by that transaction, run `sudo apache2ctl configtest`, then run
`sudo systemctl reload apache2`. Inspect the Apache error log if rollback
validation or reload fails.

Record the external checks in the [P1.5 acceptance record](../docs/p1.5-https-acceptance.md).
