"""Share the portal with computers on the same trusted network, over HTTPS.

    python share.py --check    show the network details and change nothing
    python share.py            start the portal on this computer's network address

Run it in place of the local server. It listens on one private address only,
never on every interface, and never changes the firewall or the router.
"""

import hashlib
import ipaddress
import os
import socket
import ssl
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PORT = 8443


def address():
    """The address used for the default route. No packet is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            ip = s.getsockname()[0]
        except OSError:
            raise SystemExit("No network connection found.")
    value = ipaddress.ip_address(ip)
    if not value.is_private or value.is_loopback or value.is_link_local:
        raise SystemExit(f"{ip} is not a private network address. Not sharing.")
    return ip


def category(ip):
    """Windows network type, or an empty string when it cannot be read."""
    if os.name != "nt":
        return ""
    command = (
        f"$i=(Get-NetIPAddress -IPAddress {ip}).InterfaceIndex;"
        "(Get-NetConnectionProfile -InterfaceIndex $i).NetworkCategory"
    )
    try:
        return subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            capture_output=True,
            text=True,
            timeout=20,
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def certificate(ip, folder):
    """Create or reuse a certificate for this address. The key stays in the data folder."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    cert_path, key_path = folder / f"{ip}.crt", folder / f"{ip}.key"
    now = datetime.now(timezone.utc)
    if cert_path.is_file() and key_path.is_file():
        old = x509.load_pem_x509_certificate(cert_path.read_bytes())
        if old.not_valid_after_utc > now + timedelta(days=2):
            return cert_path, key_path
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "HackCrypt Judge " + ip)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    os.chmod(key_path, 0o600)
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def fingerprint(path):
    digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(path.read_text())).hexdigest()
    return ":".join(digest[i : i + 2] for i in range(0, 64, 2)).upper()


def main():
    ip = address()
    kind = category(ip)
    url = f"https://{ip}:{PORT}/hackcrypt/evaluation/"
    print("Network address  ", ip)
    print("Windows network  ", kind or "unknown")
    print("Portal address   ", url)
    if kind == "Public":
        print(
            "\nWindows treats this network as Public. Share only on a network you control,"
            "\nsuch as your own router or hotspot. Do not share on open or guest Wi-Fi."
        )
    if "--check" in sys.argv:
        return
    if kind == "Public" and "--trusted" not in sys.argv:
        raise SystemExit("\nIf you control this network, run: python share.py --trusted")
    # Set before the application reads .env, so sign-in cookies require HTTPS.
    os.environ["COOKIE_SECURE"] = "1"
    import core
    import uvicorn

    if not core.ACCOUNTS or len(core.SECRET) < 32:
        raise SystemExit("Run python setup.py first.")
    cert, key = certificate(ip, core.DATA / "tls")
    print("\nCertificate SHA-256 fingerprint. Read it to each evaluator in person.")
    print(fingerprint(cert))
    print("\nPress Ctrl+C to stop sharing.\n")
    uvicorn.run(
        "app:app",
        host=ip,
        port=PORT,
        workers=1,
        ssl_certfile=str(cert),
        ssl_keyfile=str(key),
        access_log=False,
    )


if __name__ == "__main__":
    main()
