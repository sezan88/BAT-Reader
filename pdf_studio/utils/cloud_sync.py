"""Google Drive two-way cloud sync with keyring OAuth token storage and offline queue."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import shutil
import socket
import threading
from typing import Callable, Optional

from core.security import SecretVault
from db.storage import StorageManager

logger = logging.getLogger("pdf_studio.cloud_sync")

DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive.file"]
DRIVE_FOLDER_NAME = "PDF Studio"
OAUTH_CLIENT_CONFIG_SECRET = "gdrive_client_config_json"


def _file_md5(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def is_online(timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection(("www.googleapis.com", 443), timeout=timeout):
            return True
    except OSError:
        return False


class CloudSyncManager:
    """Manages Google Drive OAuth2 connection, two-way file sync, and offline queue."""

    def __init__(self, storage: StorageManager, vault: SecretVault) -> None:
        self.storage = storage
        self.vault = vault
        self._lock = threading.RLock()

    def is_connected(self) -> bool:
        return bool(self.vault.load_oauth_token().strip())

    def has_client_config(self) -> bool:
        return bool(self.vault.get_secret(OAUTH_CLIENT_CONFIG_SECRET, "").strip())

    def set_client_config_json(self, json_text: str) -> None:
        parsed = json.loads(json_text)
        if "installed" not in parsed and "web" not in parsed:
            raise ValueError(
                "Invalid Google OAuth client JSON: expected 'installed' or 'web' credentials."
            )
        self.vault.set_secret(OAUTH_CLIENT_CONFIG_SECRET, json.dumps(parsed))

    def disconnect(self) -> None:
        self.vault.save_oauth_token("")

    def connect_oauth_async(
        self,
        on_success: Callable[[str], None],
        on_error: Callable[[str], None],
    ) -> None:
        """Run Google OAuth2 desktop browser flow in a background thread."""
        cfg_raw = self.vault.get_secret(OAUTH_CLIENT_CONFIG_SECRET, "")
        if not cfg_raw:
            on_error(
                "Google OAuth client_secrets.json is not configured.\n"
                "Load your Google OAuth Client JSON in Settings first."
            )
            return

        def worker() -> None:
            try:
                from google_auth_oauthlib.flow import InstalledAppFlow

                cfg = json.loads(cfg_raw)
                flow = InstalledAppFlow.from_client_config(cfg, DRIVE_SCOPES)
                creds = flow.run_local_server(port=0, timeout_seconds=120)
                self.vault.save_oauth_token(creds.to_json())
                on_success("Connected to Google Drive successfully.")
            except Exception as exc:
                logger.exception("Google OAuth failed")
                on_error(f"Google Drive connection failed: {exc}")

        threading.Thread(target=worker, daemon=True, name="PDFStudio-GAuth").start()

    def _build_service(self):
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        tok_raw = self.vault.load_oauth_token()
        if not tok_raw:
            raise RuntimeError("Google Drive is not connected.")

        creds = Credentials.from_authorized_user_info(json.loads(tok_raw), DRIVE_SCOPES)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            self.vault.save_oauth_token(creds.to_json())

        return build("drive", "v3", credentials=creds, cache_discovery=False)

    def _get_or_create_folder(self, service) -> str:
        query = (
            f"name = '{DRIVE_FOLDER_NAME}' and "
            "mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        )
        res = service.files().list(q=query, spaces="drive", fields="files(id, name)").execute()
        files = res.get("files", [])
        if files:
            return files[0]["id"]

        meta = {
            "name": DRIVE_FOLDER_NAME,
            "mimeType": "application/vnd.google-apps.folder",
        }
        created = service.files().create(body=meta, fields="id").execute()
        return created["id"]

    def sync_file_async(
        self,
        local_path: str,
        on_status: Callable[[str], None],
        on_complete: Callable[[str, bool], None],
        on_error: Callable[[str], None],
    ) -> None:
        """
        Two-way sync local_path with Google Drive in background thread.
        on_complete(message, downloaded_newer_from_drive)
        """
        if not self.is_connected():
            on_error("Connect Google Drive in Settings before syncing.")
            return

        abs_path = os.path.abspath(local_path)
        if not os.path.isfile(abs_path):
            on_error("Open and save a PDF file before syncing.")
            return

        def worker() -> None:
            with self._lock:
                if not is_online():
                    self.storage.enqueue_sync(abs_path, action="sync")
                    on_status("Queued (Offline)")
                    on_complete("Offline mode: Sync queued and will run when online.", False)
                    return

                try:
                    on_status("Syncing...")
                    # First flush any previously queued items
                    self._flush_queue_internal()
                    downloaded = self._sync_single_file(abs_path)
                    on_status("Synced")
                    if downloaded:
                        on_complete(
                            f"Downloaded newer version of '{os.path.basename(abs_path)}' from Google Drive.",
                            True,
                        )
                    else:
                        on_complete(
                            f"Uploaded '{os.path.basename(abs_path)}' to Google Drive.",
                            False,
                        )
                except Exception as exc:
                    logger.exception("Google Drive sync error")
                    self.storage.enqueue_sync(abs_path, action="sync")
                    on_status("Queued (Retry)")
                    on_error(f"Sync failed (queued for retry): {exc}")

        threading.Thread(target=worker, daemon=True, name="PDFStudio-Sync").start()

    def flush_offline_queue_async(self, on_status: Optional[Callable[[str], None]] = None) -> None:
        if not self.is_connected():
            return
        pending = self.storage.get_pending_syncs()
        if not pending:
            return

        def worker() -> None:
            with self._lock:
                if not is_online():
                    if on_status:
                        on_status("Queued (Offline)")
                    return
                try:
                    if on_status:
                        on_status("Syncing Queue...")
                    self._flush_queue_internal()
                    if on_status:
                        on_status("Synced")
                except Exception as exc:
                    logger.warning("Queue flush failed: %s", exc)
                    if on_status:
                        on_status("Sync Error")

        threading.Thread(target=worker, daemon=True, name="PDFStudio-SyncQueue").start()

    def _flush_queue_internal(self) -> None:
        pending = self.storage.get_pending_syncs()
        for item in pending:
            path = item["local_path"]
            qid = item["id"]
            if not os.path.isfile(path):
                self.storage.mark_sync_done(qid)
                continue
            try:
                self._sync_single_file(path)
                self.storage.mark_sync_done(qid)
            except Exception as exc:
                self.storage.mark_sync_error(qid, str(exc))
                raise

    def _sync_single_file(self, abs_path: str) -> bool:
        """Perform two-way timestamp + MD5 sync for one PDF. Returns True if downloaded."""
        from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

        service = self._build_service()
        folder_id = self._get_or_create_folder(service)
        fname = os.path.basename(abs_path).replace("'", "\\'")
        query = f"name = '{fname}' and '{folder_id}' in parents and trashed = false"
        res = (
            service.files()
            .list(
                q=query,
                spaces="drive",
                fields="files(id, name, modifiedTime, md5Checksum)",
            )
            .execute()
        )
        remote_files = res.get("files", [])
        local_md5 = _file_md5(abs_path)
        local_mtime = os.path.getmtime(abs_path)

        if not remote_files:
            media = MediaFileUpload(abs_path, mimetype="application/pdf", resumable=True)
            meta = {"name": os.path.basename(abs_path), "parents": [folder_id]}
            service.files().create(body=meta, media_body=media, fields="id").execute()
            return False

        remote = remote_files[0]
        remote_id = remote["id"]
        remote_md5 = remote.get("md5Checksum", "")
        if remote_md5 == local_md5:
            return False

        import datetime

        remote_dt = datetime.datetime.fromisoformat(
            remote["modifiedTime"].replace("Z", "+00:00")
        ).timestamp()

        if remote_dt > local_mtime + 2.0:
            # Remote is newer -> backup local and download remote
            try:
                shutil.copy2(abs_path, abs_path + ".bak")
            except Exception:
                pass
            req = service.files().get_media(fileId=remote_id)
            buf = io.BytesIO()
            downloader = MediaIoBaseDownload(buf, req)
            done = False
            while not done:
                _, done = downloader.next_chunk()
            with open(abs_path, "wb") as f:
                f.write(buf.getvalue())
            return True
        else:
            # Local is newer -> upload update
            media = MediaFileUpload(abs_path, mimetype="application/pdf", resumable=True)
            service.files().update(fileId=remote_id, media_body=media).execute()
            return False
