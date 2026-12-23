"""The worker's Windows packaging probes must leave host certificate stores alone."""
import os

import pytest

from forchat.tools._certificate_store import certificate_store_problem
from forchat.tools.run_command import run_command


@pytest.mark.parametrize("command", [
    "try { $cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject 'CN=fixture' } catch {}",
    "$store = New-Object System.Security.Cryptography.X509Certificates.X509Store('Root','CurrentUser'); "
    "$store.Open('ReadWrite'); $store.Add($cert); $store.Close()",
    r"Import-Certificate -FilePath test.cer -CertStoreLocation Cert:\CurrentUser\Root",
    r"Move-Item -Path Cert:\CurrentUser\My\123 -Destination Cert:\CurrentUser\TrustedPublisher",
    ["certutil.exe", "-user", "-addstore", "root", "test.cer"],
    r"reg add HKCU\Software\Microsoft\SystemCertificates\Root\Certificates",
])
def test_reject_common_host_certificate_mutations(command, monkeypatch):
    assert certificate_store_problem(command)
    if os.name == "nt":
        from forchat import subproc
        monkeypatch.setattr(subproc, "run", lambda *args, **kwargs: pytest.fail("probe was launched"))
        if isinstance(command, list):
            monkeypatch.setenv("FORCHAT_COMMAND_ALLOWLIST", "certutil.exe")
        assert "Windows 证书库" in run_command(command)


@pytest.mark.parametrize("command", [
    r"Get-ChildItem Cert:\CurrentUser\Root",
    "Get-AuthenticodeSignature .\\probe.exe",
    ["certutil", "-user", "-store", "Root"],
    r"$store = [System.Security.Cryptography.X509Certificates.X509Store]::new('Root', 'CurrentUser'); "
    "$store.Open('ReadOnly'); $store.Certificates; $store.Close()",
    r"$cert = Get-ChildItem Cert:\CurrentUser\My; Set-AuthenticodeSignature program.exe $cert",
])
def test_preserve_signing_with_existing_identity_and_read_only_diagnostics(command):
    assert certificate_store_problem(command) is None
