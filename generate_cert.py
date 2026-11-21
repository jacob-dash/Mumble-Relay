#!/usr/bin/env python3
"""
SSL Certificate Generator for Mumble Client
Generates cert.pem and key.pem files required for Mumble connection
"""

from cryptography import x509
from cryptography.x509.oid import NameOID
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
import datetime
import os

def generate_ssl_certificate():
    """Generate SSL certificate and private key for Mumble client"""
    
    # Generate private key
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )
    
    # Create certificate subject
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, "US"),
        x509.NameAttribute(NameOID.STATE_OR_PROVINCE_NAME, "State"),
        x509.NameAttribute(NameOID.LOCALITY_NAME, "City"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Mumble Bot"),
        x509.NameAttribute(NameOID.COMMON_NAME, "mumble-bot"),
    ])
    
    # Create certificate
    cert = x509.CertificateBuilder().subject_name(
        subject
    ).issuer_name(
        issuer
    ).public_key(
        private_key.public_key()
    ).serial_number(
        x509.random_serial_number()
    ).not_valid_before(
        datetime.datetime.utcnow()
    ).not_valid_after(
        datetime.datetime.utcnow() + datetime.timedelta(days=365)
    ).add_extension(
        x509.SubjectAlternativeName([
            x509.DNSName("localhost"),
        ]),
        critical=False,
    ).sign(private_key, hashes.SHA256())
    
    # Write private key to file
    with open("key.pem", "wb") as f:
        f.write(private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption()
        ))
    
    # Write certificate to file
    with open("cert.pem", "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    
    print("✅ SSL Certificate files generated successfully!")
    print("📁 Files created:")
    print("   - cert.pem (Certificate)")
    print("   - key.pem (Private Key)")
    print("\n🔒 These files will be valid for 1 year.")
    
    # Check if files exist and show their sizes
    if os.path.exists("cert.pem") and os.path.exists("key.pem"):
        cert_size = os.path.getsize("cert.pem")
        key_size = os.path.getsize("key.pem")
        print(f"\n📊 File sizes:")
        print(f"   - cert.pem: {cert_size} bytes")
        print(f"   - key.pem: {key_size} bytes")

if __name__ == "__main__":
    try:
        generate_ssl_certificate()
    except ImportError:
        print("❌ Error: 'cryptography' library is required.")
        print("📦 Install it with: pip install cryptography")
    except Exception as e:
        print(f"❌ Error generating certificate: {e}")