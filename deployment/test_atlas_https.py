import argparse
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("atlas_https", Path(__file__).with_name("atlas-https.py"))
atlas = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(atlas)


class AtlasHttpsTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temporary)
        self.apache = self.root / "apache"
        self.enabled = self.apache / "sites-enabled"
        self.available = self.apache / "sites-available"
        self.backups = self.root / "backups"
        self.acme = self.root / "acme"
        self.frontend = self.root / "dist"
        self.cert = self.root / "fullchain.pem"
        self.key = self.root / "privkey.pem"
        self.args = argparse.Namespace(cert=self.cert, key=self.key)
        for folder in (self.enabled, self.available, self.frontend,
                       self.acme / atlas.CHALLENGE.lstrip("/")):
            folder.mkdir(parents=True)
        self.enterContext(patch.multiple(atlas, APACHE=self.apache, BACKUPS=self.backups,
                                         ACME=self.acme, FRONTEND=self.frontend,
                                         PRIVATE=self.root / "private", ROOT_UID=os.getuid()))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.errors = self.enterContext(redirect_stderr(io.StringIO()))
        self.http = self.available / "atlas.conf"
        self.http_link = self.enabled / self.http.name
        self.http_link.symlink_to(self.http)
        self.http.write_bytes(f"<VirtualHost *:80>\r\nServerName {atlas.DOMAIN}\r\n"
                              "</VirtualHost>\r\n".encode())
        self.http_dump = f"*:80 {atlas.DOMAIN} ({self.http_link}:1)\n"

    def mocked_inspection(self, dump, modules=atlas.REQUIRED):
        return patch.multiple(
            atlas, apache=unittest.mock.Mock(side_effect=[
                dump, "\n".join(f" {module}_module (shared)" for module in modules)]),
            validate_certificate=unittest.mock.Mock(return_value="notAfter=example"),
        )

    def test_diagnose_and_plan_are_read_only_with_existing_ssl(self):
        tls = self.available / "atlas-le-ssl.conf"
        tls_link = self.enabled / tls.name
        tls_link.symlink_to(tls)
        tls.write_text(f"<IfModule mod_ssl.c>\n<VirtualHost *:443>\nServerName {atlas.DOMAIN}\n"
                       f'SSLCertificateFile "{self.cert}"\nSSLCertificateKeyFile "{self.key}"\n'
                       f"{atlas.CERTBOT_OPTIONS}\n</VirtualHost>\n</IfModule>\n")
        before = {path: path.read_bytes() for path in (self.http, tls)}
        with self.mocked_inspection(self.http_dump + f"*:443 {atlas.DOMAIN} ({tls_link}:2)"):
            changes, inventory = atlas.inspect(argparse.Namespace(cert=None, key=None))
            atlas.validate_certificate.assert_called_once_with(self.cert, self.key)
        token = atlas.show_plan(changes, inventory)
        self.assertEqual(len(token), 64)
        self.assertFalse(self.backups.exists())
        self.assertEqual(before, {path: path.read_bytes() for path in before})
        self.assertEqual({change.path for change in changes}, {self.http, tls})
        self.assertTrue(all(change.enable is None for change in changes))
        self.assertIn(atlas.CERTBOT_OPTIONS, next(change.after for change in changes if change.path == tls))
        for value in (self.http_link.name, tls_link.name, "Loaded Apache modules",
                      "notAfter=example", "Backup directory", "Plan ID"):
            self.assertIn(value, self.output.getvalue())

    def test_backup_and_module_failures_are_reported_together(self):
        self.backups.symlink_to(self.frontend)
        with self.mocked_inspection(self.http_dump, modules={"ssl"}):
            with self.assertRaisesRegex(atlas.DeploymentError, "Resolve the errors"):
                atlas.inspect(self.args)
        self.assertIn("Administrator must enable Apache modules", self.errors.getvalue())
        self.assertIn("Prepare configuration backup: secure", self.errors.getvalue())
        self.assertIn("notAfter=example", self.output.getvalue())

    def test_shared_file_and_alias_conflicts(self):
        for shared in (
            f" port 80 namevhost bioprozium.org ({self.http_link}:4)\n",
            "   wild alias *.bioprozium.org\n",
            f" port 80 namevhost {atlas.DOMAIN} ({self.http_link}:4)\n",
        ):
            with self.subTest(shared=shared):
                hosts, defaults = atlas.vhost_inventory(
                    "*:80 is a NameVirtualHost\n"
                    f" default server {atlas.DOMAIN} ({self.http_link}:1)\n"
                    f" port 80 namevhost {atlas.DOMAIN} ({self.http_link}:1)\n" + shared)
                self.assertEqual(defaults["*:80"][0], atlas.DOMAIN)
                with self.assertRaisesRegex(atlas.DeploymentError, "Shared|conflict"):
                    atlas.site_changes(hosts)

    def test_disabled_ssl_conflict_and_unmanaged_directives(self):
        dormant = self.available / "older-ssl.conf"
        dormant.write_text(f"<VirtualHost *:443>\nServerName {atlas.DOMAIN}\n</VirtualHost>\n")
        hosts, _ = atlas.vhost_inventory(self.http_dump)
        with self.assertRaisesRegex(atlas.DeploymentError, "disabled Atlas"):
            atlas.site_changes(hosts)
        before = self.http.read_text()
        self.http.write_text(before.replace("</VirtualHost>", "ServerAlias bioprozium.org\n</VirtualHost>"))
        with self.assertRaisesRegex(atlas.DeploymentError, "ServerAlias"):
            atlas.dedicated_site(self.http, hosts)
        self.http.write_text(f"Include conf-enabled/anything.conf\n{before}")
        with self.assertRaisesRegex(atlas.DeploymentError, "expected only standalone"):
            atlas.dedicated_site(self.http, hosts)

    def test_generated_configuration(self):
        http = atlas.render("80", self.cert, self.key)
        tls = atlas.render("443", self.cert, self.key)
        self.assertIn(f'Alias "{atlas.CHALLENGE}" "{self.acme}{atlas.CHALLENGE}"', http)
        self.assertIn("!^/\\.well-known/acme-challenge/[A-Za-z0-9_-]+$", http)
        self.assertIn(f"https://{atlas.DOMAIN}%{{REQUEST_URI}} [R=308,END,NE]", http)
        self.assertIn(f'ProxyPass        "/api/v1/" "{atlas.API}/api/v1/"', tls)
        self.assertNotIn('ProxyPass        "/"', tls)
        private = tls.split(f'<Directory "{atlas.PRIVATE}">', 1)[1].split("</Directory>", 1)[0]
        self.assertIn("AllowOverride None", private)
        self.assertIn("Require all denied", private)
        for directive in ('docs|redoc|openapi', 'CacheDisable /', 'no-gzip=1 no-brotli=1',
                          'ProxyErrorOverride Off', 'MaxRanges none', 'AllowOverride None'):
            self.assertIn(directive, tls)
        self.assertNotIn("If-None-Match", tls)

    def initial_plan(self):
        with self.mocked_inspection(self.http_dump):
            return atlas.inspect(self.args)

    def staged_dump(self):
        return self.http_dump + f"*:443 {atlas.DOMAIN} ({self.enabled / 'zz-atlas-https.conf'}:1)"

    def test_successful_apply_and_repeat(self):
        changes, inventory = self.initial_plan()
        with patch.object(atlas, "apache", side_effect=["Syntax OK", self.staged_dump()]) as apache:
            with patch.multiple(atlas, run=unittest.mock.Mock(), smoke_check=unittest.mock.Mock()):
                atlas.apply(changes, inventory)
                atlas.run.assert_called_once_with("Gracefully reload Apache", "systemctl", "reload", "apache2")
                atlas.smoke_check.assert_called_once_with(wait_for_reload=True)
            self.assertEqual(apache.call_args_list[0].args[-1], "configtest")
        self.assertEqual(len(list(self.backups.iterdir())), 1)
        with self.mocked_inspection(self.staged_dump()):
            again, inventory = atlas.inspect(self.args)
        self.assertTrue(all(change.before == change.after for change in again))
        with patch.multiple(atlas, run=unittest.mock.Mock(), smoke_check=unittest.mock.Mock()):
            atlas.apply(again, inventory)
            atlas.run.assert_not_called()
            atlas.smoke_check.assert_called_once_with()
        self.assertEqual(len(list(self.backups.iterdir())), 1)

    def test_failed_configtest_rolls_back_without_reload(self):
        changes, inventory = self.initial_plan()
        before = self.http.read_bytes()
        with patch.object(atlas, "apache", side_effect=atlas.DeploymentError("bad directive")):
            with patch.object(atlas, "run") as command:
                with self.assertRaisesRegex(atlas.DeploymentError, "Validate staged.*bad directive"):
                    atlas.apply(changes, inventory)
                command.assert_not_called()
        self.assertEqual(self.http.read_bytes(), before)
        self.assertFalse((self.available / "zz-atlas-https.conf").exists())
        self.assertFalse(os.path.lexists(self.enabled / "zz-atlas-https.conf"))

    def test_failed_probe_restores_files_and_reloads_previous_config(self):
        changes, inventory = self.initial_plan()
        self.http.chmod(0o640)
        before = self.http.read_bytes()
        with patch.object(atlas, "apache", side_effect=["Syntax OK", self.staged_dump(), "Syntax OK"]):
            with patch.object(atlas, "run") as command:
                with patch.object(atlas, "smoke_check", side_effect=atlas.DeploymentError("health failed")):
                    with self.assertRaisesRegex(atlas.DeploymentError, "health failed.*restored"):
                        atlas.apply(changes, inventory)
                self.assertEqual([call.args[0] for call in command.call_args_list],
                                 ["Gracefully reload Apache", "Reload restored Apache configuration"])
        backup = next(self.backups.iterdir())
        self.assertTrue((backup / "manifest.json").is_file())
        self.assertEqual((backup / self.http.name).read_bytes(), before)
        self.assertEqual(self.http.read_bytes(), before)
        self.assertEqual(self.http.stat().st_mode & 0o777, 0o640)
        self.assertTrue(self.http_link.is_symlink())
        self.assertFalse(os.path.lexists(self.enabled / "zz-atlas-https.conf"))

    def test_staged_routing_check_protects_other_site_default(self):
        foreign = self.enabled / "zzz-bioprozium.conf"
        prior = f"*:443 bioprozium.org ({foreign}:1)"
        after = ("*:443 is a NameVirtualHost\n"
                 f" default server {atlas.DOMAIN} ({self.enabled / 'zz-atlas-https.conf'}:1)\n"
                 f" port 443 namevhost bioprozium.org ({foreign}:1)\n")
        with patch.object(atlas, "apache", return_value=after):
            with self.assertRaisesRegex(atlas.DeploymentError, "Apache default changed"):
                atlas.validate_vhosts(atlas.vhost_inventory(prior))

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL is unavailable")
    def test_valid_certificate_and_wrong_hostname_or_key(self):
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-days", "1", "-subj", f"/CN={atlas.DOMAIN}", "-addext",
                        f"subjectAltName=DNS:{atlas.DOMAIN}", "-out", self.cert, "-keyout", self.key],
                       check=True, capture_output=True)
        with patch.dict(os.environ, {"SSL_CERT_FILE": str(self.cert)}):
            self.assertIn("notAfter=", atlas.validate_certificate(self.cert, self.key))
            with patch.object(atlas, "DOMAIN", "another.example"):
                with self.assertRaisesRegex(atlas.DeploymentError, "Verify certificate dates"):
                    atlas.validate_certificate(self.cert, self.key)
            with self.assertRaisesRegex(atlas.DeploymentError, "matching private key"):
                atlas.validate_certificate(self.cert, self.cert)


if __name__ == "__main__":
    unittest.main()
