"""Create an environment-specific constrained local CA and HTTPS certificate.

Run outside the checkout. Only the public CA certificate is installed in client
trust stores; its private key stays with the local operator.
"""

import argparse
import ipaddress
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", choices=("staging", "production"), required=True)
    parser.add_argument("--address", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    address = ipaddress.ip_address(args.address)
    if not address.is_private:
        parser.error("This local profile requires a private VM address")
    folder = args.output.resolve()
    repo = Path(__file__).resolve().parents[2]
    if folder == repo or repo in folder.parents:
        parser.error("Private PKI material must stay outside the checkout")
    folder.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        subprocess.run(["icacls", str(folder), "/inheritance:r", "/grant:r",
                        f"{os.getlogin()}:(OI)(CI)F"], check=True, capture_output=True)
    else:
        folder.chmod(0o700)
    hostname = f"{args.environment}.migrationguard.test"
    now = datetime.now(UTC)
    ca_key_path, ca_path = folder / "ca.key", folder / "ca.crt"
    if ca_key_path.exists() != ca_path.exists():
        parser.error("Incomplete existing CA; inspect it rather than replacing trust")
    if ca_path.exists():
        ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)
        ca = x509.load_pem_x509_certificate(ca_path.read_bytes())
    else:
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,
                                           f"MigrationGuard local {args.environment} CA")])
        ca = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
              .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
              .not_valid_before(now - timedelta(minutes=5))
              .not_valid_after(now + timedelta(days=365))
              .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
              .add_extension(x509.KeyUsage(False, False, False, False, False, True, True,
                                          False, False), critical=True)
              .add_extension(x509.NameConstraints(
                  permitted_subtrees=[x509.DNSName(hostname), x509.IPAddress(
                      ipaddress.ip_network(f"{address}/{address.max_prefixlen}")
                  )], excluded_subtrees=None,
              ), critical=True).sign(ca_key, hashes.SHA256()))
        ca_key_path.write_bytes(ca_key.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()))
        ca_path.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    leaf = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)]))
            .issuer_name(ca.subject).public_key(leaf_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=90))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([
                x509.DNSName(hostname), x509.IPAddress(address),
            ]), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    (folder / "server.key").write_bytes(leaf_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    (folder / "server.crt").write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    if os.name != "nt":
        ca_key_path.chmod(0o600)
        (folder / "server.key").chmod(0o600)
    print(f"{hostname}: CA SHA256 {ca.fingerprint(hashes.SHA256()).hex()}")


if __name__ == "__main__":
    main()
