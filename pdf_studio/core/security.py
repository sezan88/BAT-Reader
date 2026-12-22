"""Security suite: encrypted vault, digital signature verification, stegano scan, metadata stripper."""

from __future__ import annotations

import base64
import datetime
import hashlib
import io
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

import keyring
import numpy as np
import pymupdf
from cryptography import x509
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding as asym_padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs7
from PIL import Image
from pyasn1.codec.der import decoder as der_decoder, encoder as der_encoder
from pyasn1.type import univ
from pyasn1_modules import rfc5652
from pypdf import PdfReader

logger = logging.getLogger("pdf_studio.security")

KEYRING_SERVICE = "PDFStudio"
KEYRING_FERNET_USER = "fernet_master_key"
KEYRING_GDRIVE_USER = "gdrive_oauth_token"
MAX_STEG_IMAGE_PIXELS = 20_000_000


def _restrict_win_acl(path: str, is_dir: bool = False) -> None:
    """Restrict file or directory ACL to the current Windows user (best effort)."""
    if sys.platform != "win32":
        return
    username = os.environ.get("USERNAME", "").strip()
    if not username:
        return
    try:
        grant = f"{username}:(OI)(CI)F" if is_dir else f"{username}:F"
        r1 = subprocess.run(
            ["icacls", path, "/grant:r", grant],
            check=False,
            capture_output=True,
            creationflags=0x08000000,
        )
        if r1.returncode == 0:
            subprocess.run(
                ["icacls", path, "/inheritance:r"],
                check=False,
                capture_output=True,
                creationflags=0x08000000,
            )
        if not is_dir and os.path.isfile(path):
            try:
                with open(path, "rb"):
                    pass
            except OSError:
                subprocess.run(
                    ["icacls", path, "/reset"],
                    check=False,
                    capture_output=True,
                    creationflags=0x08000000,
                )
    except Exception:
        pass


def wipe_secret_buffer(b: bytearray) -> None:
    """Overwrite a mutable bytearray secret buffer with zeros."""
    for i in range(len(b)):
        b[i] = 0


def _app_data_dir() -> str:
    base = os.path.join(os.path.expanduser("~"), ".pdf_studio")
    created = not os.path.exists(base)
    os.makedirs(base, exist_ok=True)
    if created:
        _restrict_win_acl(base, is_dir=True)
    return base


class VaultUnavailableError(RuntimeError):
    """Raised when OS keyring is unavailable and secrets cannot be stored securely."""


class VaultCorruptError(RuntimeError):
    """Raised when the encrypted vault is corrupted and was quarantined."""


class SecretVault:
    """Stores sensitive API keys encrypted with Fernet; master key kept in OS keyring."""

    def __init__(self, vault_dir: Optional[str] = None) -> None:
        self._lock = threading.RLock()
        self._dir = vault_dir or _app_data_dir()
        os.makedirs(self._dir, exist_ok=True)
        self._vault_path = os.path.join(self._dir, "secrets.enc")
        self.available: bool = False
        self._corrupt_detected: bool = False
        self._fernet: Optional[Fernet] = None
        key = self._get_or_create_master_key()
        if key is not None:
            try:
                self._fernet = Fernet(key)
                self.available = True
            except Exception as exc:
                logger.error("Failed initializing Fernet vault: %s", exc)

    def _get_or_create_master_key(self) -> Optional[bytes]:
        try:
            stored = keyring.get_password(KEYRING_SERVICE, KEYRING_FERNET_USER)
            if stored:
                return stored.encode("utf-8")
            key = Fernet.generate_key()
            keyring.set_password(KEYRING_SERVICE, KEYRING_FERNET_USER, key.decode("utf-8"))
            return key
        except Exception as exc:
            logger.warning("OS keyring unavailable; SecretVault disabled: %s", exc)
            return None

    def _quarantine_corrupt_vault(self) -> None:
        self._corrupt_detected = True
        try:
            if os.path.exists(self._vault_path):
                dst = f"{self._vault_path}.corrupt-{int(time.time())}"
                os.replace(self._vault_path, dst)
        except Exception as exc:
            logger.warning("Failed quarantining corrupt vault: %s", exc)

    def _load_all(self) -> Dict[str, str]:
        if not self.available or self._fernet is None:
            return {}
        if not os.path.exists(self._vault_path):
            return {}
        try:
            with open(self._vault_path, "rb") as f:
                enc = f.read()
            if not enc:
                return {}
            dec = self._fernet.decrypt(enc)
            data = json.loads(dec.decode("utf-8"))
            if not isinstance(data, dict):
                logger.error("Encrypted vault JSON is not a dict; quarantining.")
                self._quarantine_corrupt_vault()
                return {}
            return data
        except (InvalidToken, json.JSONDecodeError, UnicodeDecodeError) as exc:
            logger.error("Encrypted vault invalid or corrupted (%s); quarantining.", exc)
            self._quarantine_corrupt_vault()
            return {}
        except Exception as exc:
            logger.error("Failed reading encrypted vault: %s", exc)
            return {}

    def _save_all(self, data: Dict[str, str]) -> None:
        with self._lock:
            if not self.available or self._fernet is None:
                raise VaultUnavailableError("Secure storage (OS keyring) is unavailable; the key was not saved.")
            raw = json.dumps(data).encode("utf-8")
            enc = self._fernet.encrypt(raw)
            fd, tmp_path = tempfile.mkstemp(dir=self._dir, prefix=".secrets_", suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(enc)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, self._vault_path)
                try:
                    os.chmod(self._vault_path, 0o600)
                except Exception:
                    pass
                _restrict_win_acl(self._vault_path, is_dir=False)
            except Exception:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except Exception:
                        pass
                raise

    def set_secret(self, name: str, value: str) -> None:
        with self._lock:
            if not self.available:
                raise VaultUnavailableError("Secure storage (OS keyring) is unavailable; the key was not saved.")
            self._corrupt_detected = False
            data = self._load_all()
            if self._corrupt_detected:
                raise VaultCorruptError("Encrypted vault was corrupted and quarantined; refusing to overwrite.")
            if value:
                data[name] = value
            else:
                data.pop(name, None)
            self._save_all(data)

    def get_secret(self, name: str, default: str = "") -> str:
        with self._lock:
            if not self.available:
                return default
            return self._load_all().get(name, default)

    @staticmethod
    def save_oauth_token(token_json: str) -> None:
        try:
            if token_json:
                keyring.set_password(KEYRING_SERVICE, KEYRING_GDRIVE_USER, token_json)
            else:
                try:
                    keyring.delete_password(KEYRING_SERVICE, KEYRING_GDRIVE_USER)
                except Exception:
                    pass
        except Exception as exc:
            logger.warning("OS keyring unavailable for OAuth token save: %s", exc)
            raise VaultUnavailableError("Secure storage (OS keyring) is unavailable; the key was not saved.") from exc

    @staticmethod
    def load_oauth_token() -> str:
        try:
            tok = keyring.get_password(KEYRING_SERVICE, KEYRING_GDRIVE_USER)
            if tok:
                return tok
        except Exception as exc:
            logger.warning("OS keyring unavailable for OAuth token load: %s", exc)
        return ""


# ----------------------------------------------------------------------
# Feature 31: Digital Signature Verification
# ----------------------------------------------------------------------
@dataclass
class SignatureInfo:
    field_name: str
    signer_name: str
    issuer_name: str
    sign_date: str
    cert_valid_from: str
    cert_valid_to: str
    cert_currently_valid: bool
    modified_after_signing: bool
    signature_valid: bool
    status_label: str  # "INTEGRITY_OK", "INVALID", "MODIFIED_AFTER_SIGNING", "MALFORMED"
    details: str
    signer_trusted: bool = False


_DIGEST_OID_MAP = {
    "1.3.14.3.2.26": ("sha1", hashes.SHA1()),
    "2.16.840.1.101.3.4.2.1": ("sha256", hashes.SHA256()),
    "2.16.840.1.101.3.4.2.2": ("sha384", hashes.SHA384()),
    "2.16.840.1.101.3.4.2.3": ("sha512", hashes.SHA512()),
}


def _parse_pdf_date(raw_date: str) -> str:
    if not raw_date:
        return "Unknown"
    m = re.match(r"D:(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})", raw_date)
    if m:
        y, mo, d, h, mi, s = m.groups()
        return f"{y}-{mo}-{d} {h}:{mi}:{s}"
    return raw_date


def _x509_cn(name: x509.Name) -> str:
    try:
        attrs = name.get_attributes_for_oid(x509.oid.NameOID.COMMON_NAME)
        if attrs:
            return str(attrs[0].value)
    except Exception:
        pass
    return name.rfc4514_string()


def _validate_byterange(
    pdf_len: int, byte_range: list, contents: bytes, pdf_bytes: bytes
) -> Tuple[bool, str, bool]:
    """Validate PDF /ByteRange structure and /Contents hex gap."""
    if not isinstance(byte_range, list) or len(byte_range) != 4:
        return (False, "ByteRange must have exactly 4 integers.", False)
    if not all(isinstance(x, int) and not isinstance(x, bool) for x in byte_range):
        return (False, "ByteRange entries must be integers.", False)
    o1, l1, o2, l2 = byte_range
    if o1 != 0 or l1 <= 0 or o2 < o1 + l1 or l2 < 0 or o2 + l2 > pdf_len:
        return (False, "ByteRange offsets/lengths are out of bounds or overlapping.", False)
    gap = pdf_bytes[o1 + l1 : o2]
    if not (gap.startswith(b"<") and gap.endswith(b">")):
        return (False, "ByteRange gap is not a hex string (<...>).", False)
    hex_body = b"".join(gap[1:-1].split())
    if len(hex_body) % 2 != 0:
        return (False, "ByteRange gap hex string has odd length.", False)
    try:
        gap_bytes = bytes.fromhex(hex_body.decode("ascii"))
    except Exception:
        return (False, "ByteRange gap contains non-hex characters.", False)
    if gap_bytes.rstrip(b"\x00") != contents.rstrip(b"\x00"):
        return (False, "ByteRange gap does not match /Contents.", False)
    covers_whole_file = (o2 + l2) == pdf_len
    return (True, "", covers_whole_file)


def verify_pdf_signatures(file_path: str) -> List[SignatureInfo]:
    """Scan PDF for /Sig digital signatures and verify using cryptography + CMS ASN.1."""
    abs_path = os.path.abspath(file_path)
    if os.path.getsize(abs_path) > 100 * 1024 * 1024:
        raise ValueError("file too large")
    with open(abs_path, "rb") as f:
        pdf_bytes = f.read()

    reader = PdfReader(io.BytesIO(pdf_bytes))
    fields = reader.get_fields() or {}
    results: List[SignatureInfo] = []

    sig_objects: List[Tuple[str, Any]] = []
    seen_keys: set = set()

    def _add_sig(name: str, val_obj: Any) -> None:
        raw_ref = getattr(val_obj, "indirect_reference", None)
        resolved = val_obj.get_object() if hasattr(val_obj, "get_object") else val_obj
        if raw_ref is not None:
            key = ("ref", getattr(raw_ref, "idnum", id(resolved)), getattr(raw_ref, "generation", 0))
        else:
            br = tuple(int(x) for x in resolved.get("/ByteRange", [])) if hasattr(resolved, "get") else ()
            ch = hashlib.sha256(bytes(resolved.get("/Contents", b""))).hexdigest() if hasattr(resolved, "get") else ""
            key = ("val", br, ch)
        if key not in seen_keys:
            seen_keys.add(key)
            sig_objects.append((name, resolved))

    for fname, fobj in fields.items():
        if getattr(fobj, "field_type", None) == "/Sig" or (
            isinstance(fobj, dict) and fobj.get("/FT") == "/Sig"
        ):
            val = fobj.get("/V") if isinstance(fobj, dict) else getattr(fobj, "value", None)
            if val:
                _add_sig(fname, val)

    for page in reader.pages:
        for annot in page.get("/Annots") or []:
            obj = annot.get_object()
            if obj.get("/FT") == "/Sig" and obj.get("/V"):
                _add_sig(str(obj.get("/T", "Signature")), obj.get("/V"))

    for fname, sig_val in sig_objects:
        try:
            contents = bytes(sig_val.get("/Contents", b""))
            byte_range = [int(x) for x in sig_val.get("/ByteRange", [])]
            pdf_date = _parse_pdf_date(str(sig_val.get("/M", "")))

            ok_br, br_reason, covers_whole = _validate_byterange(
                len(pdf_bytes), byte_range, contents, pdf_bytes
            )
            if not ok_br or not contents:
                results.append(
                    SignatureInfo(
                        field_name=fname,
                        signer_name="Unknown",
                        issuer_name="Unknown",
                        sign_date=pdf_date,
                        cert_valid_from="Unknown",
                        cert_valid_to="Unknown",
                        cert_currently_valid=False,
                        modified_after_signing=True,
                        signature_valid=False,
                        status_label="MALFORMED",
                        details=br_reason or "Empty /Contents.",
                        signer_trusted=False,
                    )
                )
                continue

            o1, l1, o2, l2 = byte_range
            signed_data_bytes = pdf_bytes[o1 : o1 + l1] + pdf_bytes[o2 : o2 + l2]
            modified_after = not covers_whole

            # Parse DER CMS ContentInfo -> SignedData without stripping trailing zeros
            certs = pkcs7.load_der_pkcs7_certificates(contents)
            content_info, _ = der_decoder.decode(contents, asn1Spec=rfc5652.ContentInfo())
            signed_data, _ = der_decoder.decode(
                bytes(content_info["content"]), asn1Spec=rfc5652.SignedData()
            )
            signer_infos = signed_data["signerInfos"]
            if len(signer_infos) == 0 or not certs:
                raise ValueError("No SignerInfo or certificates found in PKCS#7 payload.")

            signer_info = signer_infos[0]
            digest_oid = str(signer_info["digestAlgorithm"]["algorithm"])
            if digest_oid not in _DIGEST_OID_MAP:
                results.append(
                    SignatureInfo(
                        field_name=fname,
                        signer_name=_x509_cn(certs[0].subject),
                        issuer_name=_x509_cn(certs[0].issuer),
                        sign_date=pdf_date,
                        cert_valid_from=certs[0].not_valid_before_utc.strftime("%Y-%m-%d"),
                        cert_valid_to=certs[0].not_valid_after_utc.strftime("%Y-%m-%d"),
                        cert_currently_valid=False,
                        modified_after_signing=modified_after,
                        signature_valid=False,
                        status_label="INVALID",
                        details=f"Unsupported or unknown digest OID: {digest_oid}.",
                        signer_trusted=False,
                    )
                )
                continue
            hash_name, hash_alg = _DIGEST_OID_MAP[digest_oid]

            computed_digest = hashlib.new(hash_name, signed_data_bytes).digest()
            sig_bytes = bytes(signer_info["signature"])

            # Find messageDigest & signingTime in signedAttrs
            signed_attrs = signer_info["signedAttrs"]
            embedded_digest: Optional[bytes] = None
            signing_time = pdf_date
            if signed_attrs.isValue:
                for attr in signed_attrs:
                    attr_oid = str(attr["attrType"])
                    if attr_oid == "1.2.840.113549.1.9.4":  # messageDigest
                        val_bytes, _ = der_decoder.decode(
                            bytes(attr["attrValues"][0]), asn1Spec=univ.OctetString()
                        )
                        embedded_digest = bytes(val_bytes)
                    elif attr_oid == "1.2.840.113549.1.9.5":  # signingTime
                        try:
                            t_val, _ = der_decoder.decode(bytes(attr["attrValues"][0]))
                            signing_time = str(t_val)
                        except Exception:
                            pass

            digest_matches = embedded_digest == computed_digest if embedded_digest else False

            # Re-encode signedAttrs with SET OF tag (0x31) per RFC 5652 section 5.4
            attrs_der = der_encoder.encode(signed_attrs)
            if attrs_der.startswith(b"\xa0"):
                attrs_der = b"\x31" + attrs_der[1:]

            # Identify signer certificate named by signer_info["sid"]
            sid = signer_info["sid"]
            matched_cert: Optional[x509.Certificate] = None
            sid_name = sid.getName()
            if sid_name == "issuerAndSerialNumber":
                target_serial = int(sid["issuerAndSerialNumber"]["serialNumber"])
                for cert in certs:
                    if cert.serial_number == target_serial:
                        matched_cert = cert
                        break
            else:
                # subjectKeyIdentifier
                try:
                    target_ski = bytes(sid["subjectKeyIdentifier"])
                except Exception:
                    target_ski = b""
                if target_ski:
                    for cert in certs:
                        try:
                            ext = cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier)
                            if ext.value.digest == target_ski:
                                matched_cert = cert
                                break
                        except x509.ExtensionNotFound:
                            continue

            if matched_cert is None:
                results.append(
                    SignatureInfo(
                        field_name=fname,
                        signer_name=_x509_cn(certs[0].subject),
                        issuer_name=_x509_cn(certs[0].issuer),
                        sign_date=signing_time,
                        cert_valid_from=certs[0].not_valid_before_utc.strftime("%Y-%m-%d"),
                        cert_valid_to=certs[0].not_valid_after_utc.strftime("%Y-%m-%d"),
                        cert_currently_valid=False,
                        modified_after_signing=modified_after,
                        signature_valid=False,
                        status_label="INVALID",
                        details="Signer certificate not found in signature.",
                        signer_trusted=False,
                    )
                )
                continue

            # Verify signature ONLY with the matched signer cert's public key
            verified_cert: Optional[x509.Certificate] = None
            pub = matched_cert.public_key()
            try:
                if isinstance(pub, rsa.RSAPublicKey):
                    pub.verify(sig_bytes, attrs_der, asym_padding.PKCS1v15(), hash_alg)
                    verified_cert = matched_cert
                elif isinstance(pub, ec.EllipticCurvePublicKey):
                    pub.verify(sig_bytes, attrs_der, ec.ECDSA(hash_alg))
                    verified_cert = matched_cert
            except Exception:
                verified_cert = None

            main_cert = matched_cert
            signer_cn = _x509_cn(main_cert.subject)
            issuer_cn = _x509_cn(main_cert.issuer)
            now_utc = datetime.datetime.now(datetime.timezone.utc)
            cert_valid_now = (
                main_cert.not_valid_before_utc <= now_utc <= main_cert.not_valid_after_utc
            )

            sig_ok = (verified_cert is not None) and digest_matches and (not modified_after)
            is_weak_sha1 = digest_oid == "1.3.14.3.2.26"
            is_weak_rsa = isinstance(pub, rsa.RSAPublicKey) and pub.key_size < 2048
            weak_notes: List[str] = []
            if is_weak_sha1:
                weak_notes.append("WEAK: SHA-1.")
            if is_weak_rsa:
                weak_notes.append("WEAK: RSA key < 2048 bits.")
            weak_note = (" ".join(weak_notes) + " ") if weak_notes else ""
            expiry_note = (
                ""
                if cert_valid_now
                else " Certificate is outside its validity window (not checked against signing time)."
            )
            if verified_cert is None or not digest_matches:
                status = "INVALID"
                detail = f"{weak_note}Cryptographic digest or signature verification failed.{expiry_note}"
            elif modified_after:
                status = "MODIFIED_AFTER_SIGNING"
                detail = (
                    f"{weak_note}Bytes were appended after this signature (incremental update). "
                    f"Content after the signed range is NOT covered.{expiry_note}"
                )
            elif is_weak_sha1 or is_weak_rsa:
                status = "WEAK_ALGORITHM"
                detail = (
                    f"{weak_note}Cryptographic signature ({hash_name.upper()}) and ByteRange verified intact. "
                    f"Signer identity NOT verified (no trust-chain validation).{expiry_note}"
                )
            else:
                status = "INTEGRITY_OK"
                detail = (
                    f"{weak_note}Cryptographic signature ({hash_name.upper()}) and ByteRange verified intact. "
                    f"Signer identity NOT verified (no trust-chain validation).{expiry_note}"
                )

            results.append(
                SignatureInfo(
                    field_name=fname,
                    signer_name=signer_cn,
                    issuer_name=issuer_cn,
                    sign_date=signing_time,
                    cert_valid_from=main_cert.not_valid_before_utc.strftime("%Y-%m-%d"),
                    cert_valid_to=main_cert.not_valid_after_utc.strftime("%Y-%m-%d"),
                    cert_currently_valid=cert_valid_now,
                    modified_after_signing=modified_after,
                    signature_valid=sig_ok,
                    status_label=status,
                    details=detail,
                    signer_trusted=False,
                )
            )
        except Exception as exc:
            logger.exception("Error verifying signature %s", fname)
            results.append(
                SignatureInfo(
                    field_name=fname,
                    signer_name="Parse Error",
                    issuer_name="Unknown",
                    sign_date="Unknown",
                    cert_valid_from="Unknown",
                    cert_valid_to="Unknown",
                    cert_currently_valid=False,
                    modified_after_signing=False,
                    signature_valid=False,
                    status_label="INVALID",
                    details=f"Could not parse signature container: {exc}",
                )
            )
    return results


# ----------------------------------------------------------------------
# Feature 32: Steganography Detector
# ----------------------------------------------------------------------
@dataclass
class StegoFinding:
    category: str
    severity: str  # "Clean", "Suspicious", "Detected"
    location: str
    description: str


@dataclass
class StegoReport:
    overall_status: str  # "Clean", "Suspicious", "Detected"
    images_scanned: int
    findings: List[StegoFinding] = field(default_factory=list)
    images_failed: int = 0
    images_skipped: int = 0


def scan_pdf_steganography(
    file_path: str,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> StegoReport:
    """LSB check only detects payloads written by the 'stegano' library format; statistical check is heuristic. A Clean result is NOT proof of absence."""
    from stegano import lsb  # Lazy load heavy/specialized module

    abs_path = os.path.abspath(file_path)
    if os.path.getsize(abs_path) > 100 * 1024 * 1024:
        raise ValueError("file too large")
    findings: List[StegoFinding] = []
    overall = "Clean"

    def elevate(level: str) -> None:
        nonlocal overall
        rank = {"Clean": 0, "Suspicious": 1, "Detected": 2}
        if rank[level] > rank[overall]:
            overall = level

    if progress_cb:
        progress_cb(0.05, "Checking PDF EOF trailer...")

    # 1. Check for unexpected data appended after final %%EOF marker
    with open(abs_path, "rb") as f:
        raw_bytes = f.read()

    # 0. Header check
    head = raw_bytes[:1024]
    hdr_idx = head.find(b"%PDF-")
    if hdr_idx == -1:
        elevate("Suspicious")
        findings.append(
            StegoFinding(
                category="Structure",
                severity="Suspicious",
                location="PDF Header",
                description="Missing/misplaced %PDF- header",
            )
        )
    elif hdr_idx > 0:
        elevate("Suspicious")
        findings.append(
            StegoFinding(
                category="Structure",
                severity="Suspicious",
                location=f"Offset {hdr_idx}",
                description=f"Data before %PDF- header (possible polyglot) at offset {hdr_idx}",
            )
        )

    eof_idx = raw_bytes.rfind(b"%%EOF")
    if eof_idx == -1:
        elevate("Suspicious")
        findings.append(
            StegoFinding(
                category="Structure",
                severity="Suspicious",
                location="PDF Trailer",
                description="Missing %%EOF marker in PDF file.",
            )
        )
    else:
        after_eof = raw_bytes[eof_idx + 5 :]
        stripped_after = after_eof.strip(b"\r\n\t \x00")
        if len(stripped_after) > 0:
            elevate("Detected")
            preview = stripped_after[:80].decode("latin-1", errors="replace")
            findings.append(
                StegoFinding(
                    category="Post-EOF Payload",
                    severity="Detected",
                    location=f"Offset {eof_idx + 5}",
                    description=(
                        f"Found {len(stripped_after)} unexpected byte(s) appended after %%EOF: "
                        f"{preview!r}"
                    ),
                )
            )

    # 2. Scan embedded images
    doc = pymupdf.open(abs_path)
    seen_xrefs = set()
    image_tasks: List[Tuple[int, int, int, int]] = []
    images_skipped = 0
    images_failed = 0
    try:
        for pno in range(doc.page_count):
            for img_info in doc.get_page_images(pno, full=True):
                xref = img_info[0]
                iw = int(img_info[2] or 0) if len(img_info) > 2 else 0
                ih = int(img_info[3] or 0) if len(img_info) > 3 else 0
                if xref not in seen_xrefs:
                    seen_xrefs.add(xref)
                    image_tasks.append((pno + 1, xref, iw, ih))

        if len(image_tasks) > 500:
            dropped = len(image_tasks) - 500
            image_tasks = image_tasks[:500]
            images_skipped += dropped
            elevate("Suspicious")
            findings.append(
                StegoFinding(
                    category="Size Guard",
                    severity="Suspicious",
                    location="Image Scan Limit",
                    description=f"Scan truncated to first 500 images ({dropped} skipped).",
                )
            )
        total_imgs = len(image_tasks)
        for idx, (page_1, xref, iw, ih) in enumerate(image_tasks):
            if progress_cb:
                progress_cb(
                    0.15 + 0.85 * (idx / max(1, total_imgs)),
                    f"Scanning image {idx + 1} of {total_imgs} (Page {page_1})...",
                )
            if iw <= 0 or ih <= 0 or iw * ih > MAX_STEG_IMAGE_PIXELS:
                images_skipped += 1
                elevate("Suspicious")
                findings.append(
                    StegoFinding(
                        category="Size Guard",
                        severity="Suspicious",
                        location=f"Page {page_1}, Image xref {xref}",
                        description=f"Skipped image ({iw}x{ih}) before extraction for size guard.",
                    )
                )
                continue
            try:
                extracted = doc.extract_image(xref)
                img_bytes = extracted.get("image", b"")
                ext = extracted.get("ext", "")
                if not img_bytes:
                    continue

                with Image.open(io.BytesIO(img_bytes)) as pil_img:
                    w, h = pil_img.size
                    if w * h > MAX_STEG_IMAGE_PIXELS:
                        images_skipped += 1
                        findings.append(
                            StegoFinding(
                                category="Size Guard",
                                severity="Suspicious",
                                location=f"Page {page_1}, Image xref {xref}",
                                description=f"Skipped oversized image ({w}x{h}) for safety.",
                            )
                        )
                        elevate("Suspicious")
                        continue

                    # 2a. Check unusual metadata keys
                    _IGNORE_META = {
                        "icc_profile", "dpi", "jfif", "jfif_version", "jfif_unit",
                        "jfif_density", "gamma", "transparency", "aspect", "adobe",
                        "adobe_transform", "progressive", "progression", "interlace", "srgb",
                    }
                    suspicious_meta: List[str] = []
                    for k, v in pil_img.info.items():
                        kl = str(k).lower()
                        if kl in _IGNORE_META or isinstance(v, (bytes, bytearray)):
                            if kl == "exif" and isinstance(v, (bytes, bytearray)) and b"UserComment" in v:
                                suspicious_meta.append(f"{k}(len={len(v)})")
                            continue
                        if kl in ("comment", "xml:com.adobe.xmp", "description") and str(v).strip():
                            suspicious_meta.append(f"{k}(len={len(str(v))})")
                        elif isinstance(v, str) and len(v) > 512:
                            suspicious_meta.append(f"{k}(len={len(v)})")
                    if suspicious_meta:
                        elevate("Suspicious")
                        findings.append(
                            StegoFinding(
                                category="Image Metadata",
                                severity="Suspicious",
                                location=f"Page {page_1}, Image xref {xref}",
                                description=f"Unusual metadata entries in {ext.upper()} stream: {suspicious_meta}",
                            )
                        )

                    # 2b. Check stegano LSB payload (pass copy because stegano closes input image)
                    rgb_img = pil_img.convert("RGB")
                    arr_for_stats = (
                        np.asarray(rgb_img, dtype=np.uint8)
                        if ext.lower() in ("png", "bmp", "tiff")
                        else None
                    )
                    try:
                        revealed = lsb.reveal(rgb_img.copy())
                        if revealed and len(str(revealed).strip()) > 0:
                            elevate("Detected")
                            snippet = str(revealed)[:120]
                            findings.append(
                                StegoFinding(
                                    category="LSB Steganography",
                                    severity="Detected",
                                    location=f"Page {page_1}, Image xref {xref}",
                                    description=f"Hidden LSB message revealed: {snippet!r}",
                                )
                            )
                    except Exception as exc:
                        # lsb.reveal raises IndexError/ValueError when no stegano terminator is present
                        if "impossible" not in str(exc).lower():
                            logger.debug("LSB reveal note on xref %s: %s", xref, exc)

                    # 2c. Statistical LSB anomaly check (for raw/PNG lossless images)
                    if arr_for_stats is not None:
                        arr = arr_for_stats
                        lsb_plane = arr & 1
                        ones_ratio = float(np.mean(lsb_plane))
                        # Natural photos rarely have exact 0.5000 uniform LSB across large region + high entropy
                        if arr.size >= 30_000 and 0.4985 <= ones_ratio <= 0.5015:
                            # Check variance of local LSB blocks
                            flat = lsb_plane.reshape(-1)
                            transitions = float(np.mean(flat[1:] != flat[:-1]))
                            if 0.495 <= transitions <= 0.505:
                                elevate("Suspicious")
                                findings.append(
                                    StegoFinding(
                                        category="LSB Statistical Anomaly",
                                        severity="Suspicious",
                                        location=f"Page {page_1}, Image xref {xref}",
                                        description=(
                                            f"Near-uniform random LSB distribution "
                                            f"(ratio={ones_ratio:.4f}, transitions={transitions:.4f})."
                                        ),
                                    )
                                )
            except Exception as exc:
                images_failed += 1
                logger.warning("Stego scan error on xref %s: %s", xref, exc)
    finally:
        doc.close()

    if images_failed > 0:
        elevate("Suspicious")
        findings.append(
            StegoFinding(
                category="Scan Coverage",
                severity="Suspicious",
                location="Embedded Images",
                description=f"{images_failed} image(s) could not be analysed",
            )
        )

    if progress_cb:
        progress_cb(1.0, f"Scan complete: {overall}")

    if not findings:
        findings.append(
            StegoFinding(
                category="Summary",
                severity="Clean",
                location="Entire Document",
                description="No hidden LSB payloads, suspicious metadata, or post-EOF data detected.",
            )
        )

    return StegoReport(
        overall_status=overall,
        images_scanned=len(image_tasks),
        findings=findings,
        images_failed=images_failed,
        images_skipped=images_skipped,
    )


# ----------------------------------------------------------------------
# Feature 33: Metadata Stripper
# ----------------------------------------------------------------------
METADATA_FIELDS = [
    ("title", "Title"),
    ("author", "Author"),
    ("subject", "Subject"),
    ("keywords", "Keywords"),
    ("creator", "Creator Software"),
    ("producer", "PDF Producer"),
    ("creationDate", "Creation Date"),
    ("modDate", "Modification Date"),
]


def read_pdf_metadata(file_path: str) -> Dict[str, str]:
    """Read standard PDF metadata fields, XMP, custom Info keys, and embedded files."""
    doc = pymupdf.open(os.path.abspath(file_path))
    try:
        meta = dict(doc.metadata or {})
        out = {key: str(meta.get(key) or "") for key, _ in METADATA_FIELDS}
        out["xmp"] = "Present" if doc.get_xml_metadata() else ""
        std_keys = {k for k, _ in METADATA_FIELDS}
        custom_count = 0
        try:
            info_xref = doc.xref_get_key(-1, "Info")
            if info_xref[0] == "xref":
                xref_num = int(info_xref[1].split()[0])
                for k in doc.xref_get_keys(xref_num):
                    if k.lower() not in std_keys and k not in ("CreationDate", "ModDate"):
                        custom_count += 1
        except Exception:
            pass
        out["custom"] = f"{custom_count} key(s)" if custom_count > 0 else ""
        ec = doc.embfile_count()
        out["embedded_files"] = f"{ec} file(s)" if ec > 0 else ""
        return out
    finally:
        doc.close()


def strip_pdf_metadata(
    file_path: str,
    output_path: str,
    fields_to_strip: Optional[List[str]] = None,
) -> str:
    """Strip all or selected metadata fields and save clean copy to output_path.

    Note: the PDF trailer /ID is not removed.
    """
    abs_in = os.path.abspath(file_path)
    abs_out = os.path.abspath(output_path)
    if abs_in == abs_out:
        raise ValueError("Output must differ from input")
    try:
        if os.path.exists(abs_out) and os.path.samefile(abs_in, abs_out):
            raise ValueError("Output must differ from input")
    except ValueError:
        raise
    except Exception:
        pass

    out_dir = os.path.dirname(abs_out) or "."
    os.makedirs(out_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=out_dir, prefix=".strip_", suffix=".pdf")
    os.close(fd)

    doc = pymupdf.open(abs_in)
    try:
        if fields_to_strip is None:
            doc.scrub(
                metadata=True,
                xml_metadata=True,
                attached_files=True,
                embedded_files=True,
                thumbnails=True,
                javascript=True,
                clean_pages=False,
                hidden_text=False,
                redactions=False,
                remove_links=False,
                reset_fields=False,
                reset_responses=False,
            )
            doc.set_metadata({k: "" for k, _ in METADATA_FIELDS})
        else:
            current = dict(doc.metadata or {})
            cleaned = dict(current)
            for key in fields_to_strip:
                if key == "xmp":
                    try:
                        doc.del_xml_metadata()
                    except Exception:
                        pass
                elif key == "embedded_files":
                    for name in list(doc.embfile_names()):
                        doc.embfile_del(name)
                elif key == "custom":
                    std_keys = {k for k, _ in METADATA_FIELDS}
                    try:
                        info_xref = doc.xref_get_key(-1, "Info")
                        if info_xref[0] == "xref":
                            xref_num = int(info_xref[1].split()[0])
                            for k in list(doc.xref_get_keys(xref_num)):
                                if k.lower() not in std_keys and k not in ("CreationDate", "ModDate"):
                                    doc.xref_set_key(xref_num, k, "null")
                    except Exception:
                        pass
                else:
                    cleaned[key] = ""
            doc.set_metadata(cleaned)

        doc.save(tmp_path, garbage=4, deflate=True)
    finally:
        doc.close()

    try:
        vdoc = pymupdf.open(tmp_path)
        try:
            if fields_to_strip is None:
                vmeta = vdoc.metadata or {}
                for k, _ in METADATA_FIELDS:
                    if vmeta.get(k):
                        raise RuntimeError(f"Metadata strip verification failed: {k} not empty")
                if vdoc.get_xml_metadata():
                    raise RuntimeError("Metadata strip verification failed: XMP still present")
                if vdoc.embfile_count() != 0:
                    raise RuntimeError("Metadata strip verification failed: embedded files remain")
        finally:
            vdoc.close()
        os.replace(tmp_path, abs_out)
        return abs_out
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
        raise
