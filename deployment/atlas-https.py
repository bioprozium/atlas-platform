#!/usr/bin/env python3
"""Install the Atlas-only Apache HTTPS integration on Ubuntu."""
import argparse
from dataclasses import dataclass
import difflib
import fcntl
from fnmatch import fnmatchcase
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import uuid

DOMAIN = "sci3datlas.bioprozium.org"
ROOT_UID = 0
APACHE = Path("/etc/apache2")
BACKUPS = Path("/var/backups/atlas")
FRONTEND = Path("/var/www/atlas/dist")
PRIVATE = Path("/srv/atlas/assets")
ACME = Path("/var/lib/atlas-acme")
CHALLENGE = "/.well-known/acme-challenge/"
API = "http://127.0.0.1:8100"
CERT_HOME = Path("/etc/letsencrypt/live") / DOMAIN
CERTBOT_OPTIONS = "Include /etc/letsencrypt/options-ssl-apache.conf"
REQUIRED = {"alias", "authz_core", "dir", "headers", "proxy", "proxy_http",
            "rewrite", "setenvif", "ssl"}


class DeploymentError(Exception):
    pass


def run(operation, *command):
    try:
        result = subprocess.run(command, capture_output=True, text=True,
                                check=True, timeout=45)
    except subprocess.CalledProcessError as exc:
        detail = "\n".join(part.strip() for part in (exc.stderr, exc.stdout) if part.strip())
        raise DeploymentError(f"{operation} (exit {exc.returncode}): {detail}") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DeploymentError(f"{operation}: {exc}") from exc
    return result.stdout + result.stderr


def apache(operation, *args):
    return run(operation, "apache2ctl", *args)


@dataclass
class Vhost:
    name: str
    address: str
    path: Path
    aliases: list[str]

    def matches(self):
        return any(fnmatchcase(DOMAIN, name.lower().rstrip("."))
                   for name in [self.name, *self.aliases])


# Apache dumps source locations with a line number. Use its effective vhost
# inventory so that sites loaded outside sites-enabled are visible too.
VHOST_ROW = re.compile(
    r"^\s*(?:(\S+:\d+)\s+|port (\d+) namevhost )(\S+) \((.+):\d+\)$"
)
DEFAULT_ROW = re.compile(r"^\s*default server (\S+) \((.+):\d+\)$")


def vhost_inventory(output):
    hosts, defaults = [], {}
    group = None
    for line in output.splitlines():
        if line.endswith(" is a NameVirtualHost"):
            group = line.split()[0]
        elif match := DEFAULT_ROW.fullmatch(line):
            defaults[group] = match.groups()
        elif match := VHOST_ROW.fullmatch(line):
            address, port, name, path = match.groups()
            host = Vhost(address=address or group, name=name, path=Path(path), aliases=[])
            hosts.append(host)
            if address:
                defaults[address] = (name, path)
            elif group is None or not group.endswith(f":{port}"):
                raise DeploymentError(f"Unrecognized Apache vhost group: {line}")
        elif match := re.fullmatch(r"\s*(?:wild )?alias (\S+)", line):
            if not hosts:
                raise DeploymentError(f"Unrecognized Apache alias: {line}")
            hosts[-1].aliases.append(match[1])
        elif line.strip().startswith(("port ", "default server ")) or re.search(r"\(.*:\d+\)$", line):
            raise DeploymentError(f"Unrecognized Apache vhost entry: {line}")
    return hosts, defaults


def dedicated_site(source, vhosts):
    """Accept whole Atlas-only site files, including Certbot's SSL wrapper."""
    body = source.read_bytes().decode()
    content = "\n".join(line.strip() for line in body.splitlines()
                        if line.strip() and not line.lstrip().startswith("#"))
    wrapper = re.fullmatch(r"<IfModule\s+(?:mod_ssl\.c|ssl_module)>\n(.*)\n</IfModule>",
                           content, re.IGNORECASE | re.DOTALL)
    if wrapper:
        content = wrapper[1]
    blocks = re.findall(r"<VirtualHost\s+\*:(80|443)>\n(.*?)\n</VirtualHost>",
                        content, re.IGNORECASE | re.DOTALL)
    remainder = re.sub(r"<VirtualHost\s+\*:(80|443)>\n.*?\n</VirtualHost>", "",
                       content, flags=re.IGNORECASE | re.DOTALL)
    ports = sorted(host.address.split(":")[-1] for host in vhosts)
    if (remainder.strip() or sorted(port for port, _ in blocks) != ports
            or re.search(r"<\/?VirtualHost\b|\\\s*$",
                         "\n".join(block for _, block in blocks), re.IGNORECASE | re.MULTILINE)):
        raise DeploymentError(f"Review {source}: expected only standalone Atlas *:80 or *:443 vhosts")
    for port, block in blocks:
        includes = re.findall(r"^Include\w*\s+.+$", block, re.IGNORECASE | re.MULTILINE)
        if includes and (port != "443" or includes != [CERTBOT_OPTIONS]):
            raise DeploymentError(f"Unsupported Apache Include in {source}: {includes[0]}")
        if re.search(r"^(?:ServerAlias|Use)\s+", block, re.IGNORECASE | re.MULTILINE):
            raise DeploymentError(f"Review {source}: found ServerAlias or an Apache macro in the Atlas vhost")
        names = re.findall(r"^ServerName\s+(.+)$", block, re.IGNORECASE | re.MULTILINE)
        if len(names) != 1 or names[0].strip('"').lower().rstrip(".") != DOMAIN:
            raise DeploymentError(f"Review {source}: vhost needs an explicit Atlas ServerName")
    return body, dict(blocks)


def certificate_paths(ssl_block, args):
    if args.cert:
        return args.cert, args.key
    paths = []
    configured = []
    for directive, default in (("SSLCertificateFile", "fullchain.pem"),
                               ("SSLCertificateKeyFile", "privkey.pem")):
        entries = re.findall(rf"^{directive}\s+(.+)$", ssl_block, re.IGNORECASE | re.MULTILINE)
        if len(entries) > 1:
            raise DeploymentError(f"Multiple {directive} entries; review the existing TLS site")
        configured.append(bool(entries))
        paths.append(Path(entries[0].strip('"')) if entries else CERT_HOME / default)
    if configured[0] != configured[1]:
        raise DeploymentError("Review incomplete certificate directives or supply --cert and --key")
    return tuple(paths)


def validate_certificate(cert, key):
    for path in (cert, key):
        if not re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(path)) or not path.is_file():
            raise DeploymentError(f"Locate certificate or key {path}; supply --cert and --key "
                                  "for an existing certificate, or provision it separately")
    info = run("Read certificate metadata", "openssl", "x509", "-in", cert, "-noout",
               "-subject", "-issuer", "-dates")
    run("Verify certificate dates, hostname and chain", "openssl", "verify", "-purpose",
        "sslserver", "-verify_hostname", DOMAIN, "-untrusted", cert, cert)
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key, password=lambda: "")
    except (OSError, ValueError) as exc:
        raise DeploymentError(f"Load certificate and matching private key ({cert}, {key}): {exc}") from exc
    return info.strip()


def render(port, cert, key, ssl_options=False):
    common = f"""    ServerName {DOMAIN}
    ProxyRequests Off
    ProxyPassInherit Off
    RewriteEngine On
    RewriteOptions IgnoreInherit
    <IfModule mod_cache.c>
        CacheDisable /
    </IfModule>
    <Directory "{PRIVATE}">
        AllowOverride None
        AllowOverrideList None
        Require all denied
    </Directory>
"""
    if port == "80":
        body = f"""    DocumentRoot "{ACME}"
    Alias "{CHALLENGE}" "{ACME}{CHALLENGE}"
    <Directory "{ACME}">
        Options None
        AllowOverride None
        AllowOverrideList None
        Require all denied
    </Directory>
    <Directory "{ACME}{CHALLENGE}">
        Options None
        AllowOverride None
        AllowOverrideList None
        Require all granted
        SetHandler default-handler
    </Directory>
    RewriteCond %{{REQUEST_URI}} !^/\\.well-known/acme-challenge/[A-Za-z0-9_-]+$
    RewriteRule ^ https://{DOMAIN}%{{REQUEST_URI}} [R=308,END,NE]
"""
    else:
        options = f"    {CERTBOT_OPTIONS}\n" if ssl_options else ""
        body = f"""    DocumentRoot "{FRONTEND}"
    SSLEngine On
    SSLCertificateFile "{cert}"
    SSLCertificateKeyFile "{key}"
{options}    AllowEncodedSlashes Off
    ProxyErrorOverride Off
    MergeSlashes On
    ProxyPreserveHost On

    RewriteCond %{{HTTP_HOST}} !^sci3datlas\\.bioprozium\\.org(?::443)?$ [NC]
    RewriteRule ^ - [R=421,END]

    <Directory "{FRONTEND}">
        Options None
        AllowOverride None
        AllowOverrideList None
        DirectoryIndex disabled
        DirectoryIndex index.html
        Require all granted
    </Directory>
    <LocationMatch "(?i)^/(?:(?:api/v1/)?(?:docs|redoc|openapi\\.json)|srv/atlas/assets|assets/sha256|\\.quarantine)(?:/|$)">
        Require all denied
    </LocationMatch>

    <Location "/api/v1/">
        RequestHeader unset Forwarded
        RequestHeader unset X-Forwarded-For
        RequestHeader unset X-Forwarded-Host
        RequestHeader set X-Forwarded-Proto "https"
        MaxRanges none
        <IfModule mod_expires.c>
            ExpiresActive Off
        </IfModule>
    </Location>
    SetEnvIf Request_URI "^" no-gzip=1 no-brotli=1
    ProxyPass        "/api/v1/" "{API}/api/v1/" connectiontimeout=5 timeout=120
    ProxyPassReverse "/api/v1/" "{API}/api/v1/"
"""
    return f"<VirtualHost *:{port}>\n{common}{body}</VirtualHost>\n"


def check_backup():
    # A private backup directory may be provisioned by the administrator or
    # created by apply. Planning only examines its path and permissions.
    parent = BACKUPS.parent
    for path in (parent, BACKUPS):
        if path == BACKUPS and not os.path.lexists(path):
            print(f"Backup directory {path} will be created with mode 0700")
            return
        info = path.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != ROOT_UID
                or info.st_mode & (0o077 if path == BACKUPS else 0o022)):
            raise DeploymentError(f"Prepare configuration backup: secure {path}; expected "
                                  "a root-owned directory (0700 for the backup directory)")
        if not os.access(path, os.W_OK | os.X_OK):
            raise DeploymentError(f"Prepare configuration backup: cannot write or traverse {path}")
    print(f"Backup directory {BACKUPS} is usable")


@dataclass
class Change:
    path: Path
    before: str | None
    after: str
    enable: Path | None = None


def site_changes(hosts):
    available, enabled = APACHE / "sites-available", APACHE / "sites-enabled"
    paths = {}
    by_port = {}
    for host in hosts:
        if not host.matches():
            continue
        port = host.address.split(":")[-1]
        if host.name.lower().rstrip(".") != DOMAIN or host.aliases:
            raise DeploymentError(f"Atlas alias or wildcard conflict in {host.path} ({host.name})")
        if host.address not in ("*:80", "*:443") or port in by_port:
            raise DeploymentError(f"Atlas vhost address or duplicate conflict at {host.path} ({host.address})")
        if host.path.parent != enabled or not host.path.is_symlink():
            raise DeploymentError(f"Expected an enabled Atlas site symlink at {host.path}")
        source = host.path.resolve(strict=True)
        if source.parent != available or not source.is_file():
            raise DeploymentError(f"Expected an Atlas site file under {available}: {source}")
        info = source.stat()
        if (info.st_uid != ROOT_UID or info.st_nlink != 1 or info.st_mode & 0o022
                or sum(link.resolve() == source for link in enabled.iterdir()) != 1):
            raise DeploymentError(f"Atlas site must be a dedicated root-owned file with one enabled link: {source}")
        by_port[port] = source
        paths.setdefault(source, []).append(host)
    if "80" not in by_port:
        raise DeploymentError("Locate the existing enabled Atlas HTTP VirtualHost in the Apache dump")
    for host in hosts:
        if not host.matches() and host.path.resolve() in paths:
            raise DeploymentError(f"Shared vhost file {host.path} also serves {host.name}")
    for site in available.glob("*.conf"):
        if site.resolve() not in paths and site.is_file():
            for line in site.read_text().splitlines():
                if re.match(r"^\s*Server(?:Name|Alias)\s+", line, re.I):
                    names = shlex.split(line, comments=True)[1:]
                    if any(fnmatchcase(DOMAIN, name.lower().rstrip(".")) for name in names):
                        # Enabled wildcard aliases were already checked using Apache's dump.
                        if not any(host.path.resolve() == site.resolve() for host in hosts):
                            raise DeploymentError(f"Review disabled Atlas vhost conflict in {site}")
    return by_port, paths


def inspect(args):
    errors = []

    def inspect_step(operation, callback):
        try:
            return callback()
        except (DeploymentError, OSError, ValueError, RuntimeError) as exc:
            errors.append(f"{operation}: {exc}")
            return None

    def inspect_modules():
        output = apache("List Apache modules", "-M")
        modules = set(re.findall(r"^\s+(\w+)_module\s+\(", output, re.MULTILINE))
        print("Loaded Apache modules:", " ".join(sorted(modules)))
        if missing := REQUIRED - modules:
            raise DeploymentError("Administrator must enable Apache modules: " + " ".join(sorted(missing)))

    def inspect_hosts():
        output = apache("Dump Apache vhosts", "-t", "-D", "DUMP_VHOSTS")
        print(output.strip())
        return vhost_inventory(output)

    inspect_step("Enumerate enabled sites", lambda: print("Enabled sites:", ", ".join(
        sorted(site.name for site in (APACHE / "sites-enabled").iterdir()))))
    inventory = inspect_step("Inspect virtual hosts", inspect_hosts)
    inspect_step("Inspect modules", inspect_modules)
    inspect_step("Inspect backup", check_backup)

    def inspect_directories():
        roots = [FRONTEND.resolve(strict=True), ACME.resolve(strict=True)]
        private = PRIVATE.resolve()
        for configured, root in zip((FRONTEND, ACME), roots):
            if (root != configured or not root.is_dir() or root == private
                    or root in private.parents or private in root.parents):
                raise DeploymentError(f"Review public directory {configured} (resolved to {root})")
        if not (ACME / CHALLENGE.lstrip("/")).is_dir():
            raise DeploymentError(f"Prepare the ACME challenge directory under {ACME}")

    inspect_step("Inspect public directories", inspect_directories)
    locations = {}
    sites = {}
    if inventory is not None:
        selection = inspect_step("Select Atlas sites", lambda: site_changes(inventory[0]))
        if selection is not None:
            locations, sources = selection
            for source, hosts in sources.items():
                site = inspect_step(f"Inspect {source}", lambda: dedicated_site(source, hosts))
                if site is not None:
                    sites[source] = site

    def inspect_certificate():
        ssl_source = locations.get("443")
        ssl_block = sites.get(ssl_source, ("", {}))[1].get("443", "")
        cert, key = certificate_paths(ssl_block, args)
        print(f"Certificate: {cert}\nPrivate key path: {key}")
        print(validate_certificate(cert, key))
        return cert, key

    certificate = inspect_step("Inspect certificate", inspect_certificate)
    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    if errors:
        raise DeploymentError("Resolve the errors above before applying.")
    changes = [Change(path, before, "\n".join(
        render(port, *certificate, ssl_options=CERTBOT_OPTIONS in blocks[port].splitlines())
        for port in sorted(blocks)))
               for path, (before, blocks) in sites.items()]
    if "443" not in locations:
        name = "zz-atlas-https.conf"
        source, link = APACHE / "sites-available" / name, APACHE / "sites-enabled" / name
        if os.path.lexists(source) or os.path.lexists(link):
            raise DeploymentError(f"Reserved Atlas TLS site path already exists: {source} or {link}")
        changes.append(Change(source, None, render("443", *certificate), link))
    return changes, inventory


def show_plan(changes, inventory):
    for change in changes:
        if change.before == change.after:
            continue
        print("".join(difflib.unified_diff((change.before or "").splitlines(keepends=True),
                                        change.after.splitlines(keepends=True),
                                        str(change.path) if change.before is not None else "/dev/null",
                                        str(change.path))), end="")
        if change.enable:
            print(f"Enable {change.enable} -> {change.path}")
    approval = hashlib.sha256()
    for change in changes:
        approval.update(repr(change).encode())
    approval.update(repr(inventory).encode())
    token = approval.hexdigest()
    print(f"Plan ID: {token}")
    return token


def atomic_write(path, contents, metadata=None):
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(contents)
            stream.flush()
            if metadata is not None:
                owner = metadata.stat()
                os.fchown(stream.fileno(), owner.st_uid, owner.st_gid)
                shutil.copystat(metadata, temporary)
            else:
                os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def smoke_check(wait_for_reload=False):
    def curl(scheme, path, *extra):
        port = 443 if scheme == "https" else 80
        return run(f"Probe Atlas {scheme.upper()} {path}", "curl", "--silent", "--show-error",
                   "--max-time", "5", "--noproxy", "*", "--resolve", f"{DOMAIN}:{port}:127.0.0.1",
                   *extra, f"{scheme}://{DOMAIN}{path}").strip()

    if wait_for_reload:
        # systemctl returns once Apache has received the graceful reload signal.
        # Retry while the new workers and TLS listener come up.
        for attempt in range(5):
            try:
                probe_routes(curl)
                break
            except DeploymentError:
                if attempt == 4:
                    raise
                time.sleep(1)
    else:
        probe_routes(curl)


def probe_routes(curl):
    if curl("https", "/api/v1/health", "--fail") != '{"status":"ok"}':
        raise DeploymentError("Probe Atlas HTTPS health: unexpected response body")
    if curl("http", "/?atlas-check=1", "-o", "/dev/null", "-w", "%{http_code} %{redirect_url}") != (
            f"308 https://{DOMAIN}/?atlas-check=1"):
        raise DeploymentError("Probe Atlas HTTP redirect: expected 308 to the canonical HTTPS URL")
    for path in ("/docs", "/redoc", "/openapi.json", "/api/v1/docs", "/srv/atlas/assets/"):
        if curl("https", path, "-o", "/dev/null", "-w", "%{http_code}") != "403":
            raise DeploymentError(f"Probe Atlas HTTPS {path}: expected 403")
    missing = f"{CHALLENGE}atlas-probe-{uuid.uuid4().hex}"
    if curl("http", missing, "-o", "/dev/null", "-w", "%{http_code}") != "404":
        raise DeploymentError("Probe Atlas HTTP ACME route: expected 404 for an absent token")


def validate_vhosts(before):
    after_hosts, after_defaults = vhost_inventory(apache("Verify staged vhosts", "-t", "-D", "DUMP_VHOSTS"))
    before_hosts, before_defaults = before
    if [host for host in before_hosts if not host.matches()] != [
            host for host in after_hosts if not host.matches()]:
        raise DeploymentError("Verify staged vhosts: non-Atlas vhost routing changed")
    for address, old_default in before_defaults.items():
        if after_defaults.get(address) != old_default:
            raise DeploymentError(f"Verify staged vhosts: Apache default changed for {address}")
    atlas = [host for host in after_hosts if host.matches()]
    if sorted(host.address for host in atlas) != ["*:443", "*:80"] or any(
            host.name != DOMAIN or host.aliases for host in atlas):
        raise DeploymentError("Verify staged vhosts: expected one Atlas vhost on each of ports 80 and 443")
    site_changes(after_hosts)


def apply(changes, inventory):
    pending = [change for change in changes if change.before != change.after]
    if not pending:
        smoke_check()
        print("Atlas site files already match and loopback probes passed")
        return
    operation = "Prepare configuration backup"
    reload_attempted = False
    written, links = [], []
    backup = None
    try:
        BACKUPS.mkdir(mode=0o700, exist_ok=True)
        backup = Path(tempfile.mkdtemp(prefix="https-", dir=BACKUPS))
        for change in pending:
            operation = f"Back up {change.path} in {backup}"
            if change.before is not None:
                if change.path.read_bytes().decode() != change.before:
                    raise DeploymentError("Site changed since planning")
                shutil.copy2(change.path, backup / change.path.name)
                owner = change.path.stat()
                saved = backup / change.path.name
                os.chown(saved, owner.st_uid, owner.st_gid)
                with saved.open("rb") as stream:
                    os.fsync(stream.fileno())
            elif os.path.lexists(change.path) or os.path.lexists(change.enable):
                raise DeploymentError("Site path appeared since planning")
        operation = f"Write recovery manifest in {backup}"
        atomic_write(backup / "manifest.json", json.dumps([
            {"path": str(change.path), "existed": change.before is not None,
             "new_link": str(change.enable) if change.enable else None} for change in pending
        ], indent=2) + "\n")
        print(f"Configuration backup: {backup}", flush=True)
        for change in pending:
            operation = f"Install {change.path}"
            metadata = backup / change.path.name if change.before is not None else None
            atomic_write(change.path, change.after, metadata)
            written.append(change)
            if change.enable:
                operation = f"Enable {change.enable}"
                change.enable.symlink_to(change.path)
                links.append(change.enable)
        operation = "Validate staged Apache configuration"
        apache(operation, "configtest")
        operation = "Validate staged Apache vhost routing"
        validate_vhosts(inventory)
        operation = "Gracefully reload Apache"
        reload_attempted = True
        run(operation, "systemctl", "reload", "apache2")
        operation = "Verify reloaded Atlas integration"
        smoke_check(wait_for_reload=True)
    except (OSError, DeploymentError, KeyboardInterrupt) as exc:
        failures = []
        actions = [(f"Remove {link}", link.unlink) for link in reversed(links)]
        for change in reversed(written):
            if change.before is None:
                actions.append((f"Remove {change.path}", change.path.unlink))
            else:
                def restore(change=change):
                    saved = backup / change.path.name
                    atomic_write(change.path, saved.read_bytes().decode(), saved)

                actions.append((f"Restore {change.path}", restore))
        for description, action in actions:
            try:
                action()
            except OSError as failure:
                failures.append(f"{description}: {failure}")
        if reload_attempted and not failures:
            try:
                apache("Validate restored Apache configuration", "configtest")
                run("Reload restored Apache configuration", "systemctl", "reload", "apache2")
            except DeploymentError as failure:
                failures.append(str(failure))
        outcome = "Rollback failed: " + "; ".join(failures) if failures else (
            "Previous Apache configuration restored" if written else "Apache configuration unchanged")
        raise DeploymentError(f"{operation}: {exc or 'interrupted'}. {outcome}. Backup: {backup}") from exc
    print("Apache configuration validated, reloaded, and Atlas loopback probes passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("diagnose", "plan", "apply"))
    parser.add_argument("--cert", type=Path, help="existing PEM full chain")
    parser.add_argument("--key", type=Path, help="matching PEM private key")
    parser.add_argument("--approve", help="plan ID printed by the plan command")
    args = parser.parse_args()
    if bool(args.cert) != bool(args.key):
        parser.error("--cert and --key must be supplied together")
    if (args.mode == "apply") != bool(args.approve):
        parser.error("apply requires --approve PLAN_ID")
    if os.geteuid() != 0:
        parser.error("run with sudo to inspect Apache configuration and certificate permissions")
    try:
        # Lock the existing directory so concurrent utility runs cannot observe
        # or approve a partially staged configuration. No lock file is created.
        directory = os.open(APACHE, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX if args.mode == "apply" else fcntl.LOCK_SH)
            changes, inventory = inspect(args)
            if args.mode != "diagnose":
                token = show_plan(changes, inventory)
                if args.mode == "apply":
                    if token != args.approve:
                        raise DeploymentError("Plan ID changed; review a fresh plan and approve that ID")
                    apply(changes, inventory)
        finally:
            os.close(directory)
    except (DeploymentError, OSError, KeyboardInterrupt) as exc:
        print(f"ERROR: {exc or 'interrupted'}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    def interrupt(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    sys.exit(main())
