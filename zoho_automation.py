import csv
import json
import os
import random
import sys
import time
from urllib.parse import quote, urlparse

import requests

from zoho_dc import (
    FATAL_TOKEN_ERRORS,
    ZOHO_DEFAULT_SIGN_BASE,
    build_accounts_try_order,
    dc_from_row,
    sign_api_base_from_accounts,
    sign_api_base_from_api_domain,
)
from PyQt6.QtCore import QObject, QMutex, QRunnable, QThreadPool, Qt, QSize, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QIcon, QPainter, QPixmap, QColor
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStyle,
    QVBoxLayout,
    QWidget,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

file_lock = QMutex()

SIGNATURE_FIELDS = [
    {"page_no": 1, "x_coord": 40, "y_coord": 320, "abs_width": 150, "abs_height": 40},
    {"page_no": 1, "x_coord": 230, "y_coord": 320, "abs_width": 150, "abs_height": 40},
    {"page_no": 1, "x_coord": 420, "y_coord": 320, "abs_width": 150, "abs_height": 40},
]


class WorkerSignals(QObject):
    log_signal = pyqtSignal(str)
    started = pyqtSignal(str)
    finished = pyqtSignal(str)
    send_success_signal = pyqtSignal(int)
    resources_changed = pyqtSignal()


class ZohoAutomationWorker(QRunnable):

    def __init__(self, worker_id, account_data, proxy, config, resource_manager):
        super().__init__()
        self.worker_id = worker_id
        self.account_data = account_data
        self.proxy = proxy
        self.config = config
        self.resource_manager = resource_manager
        self.signals = WorkerSignals()
        self.is_running = True
        self._last_token_error = None
        self.auth_failed_permanently = False

    def log(self, message):
        self.signals.log_signal.emit(f"[Worker {self.worker_id} | {self.account_data['name']}] {message}")

    def get_proxy_dict(self):
        if not self.proxy:
            return None

        proxy_str = self.proxy.strip()
        if proxy_str.count(":") == 3:
            try:
                host, port, user, password = proxy_str.split(":", 3)
                formatted_proxy = (
                    f"http://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"
                )
                return {"http": formatted_proxy, "https": formatted_proxy}
            except Exception:
                pass

        if not proxy_str.startswith("http"):
            proxy_str = f"http://{proxy_str}"

        return {"http": proxy_str, "https": proxy_str}

    def get_connection_label(self):
        return self.proxy if self.proxy else "Computer IP (Direct)"

    def _token_refresh_params(self):
        acc = self.account_data
        return {
            "refresh_token": acc["refresh_token"],
            "client_id": acc["client_id"],
            "client_secret": acc["client_secret"],
            "grant_type": "refresh_token",
        }

    def _store_zoho_region(self, dc_label, accounts_base, token_data):
        sign_base = sign_api_base_from_api_domain(token_data.get("api_domain"))
        if not sign_base:
            sign_base = sign_api_base_from_accounts(accounts_base)

        self.account_data["_zoho_dc"] = dc_label
        self.account_data["_zoho_accounts_base"] = accounts_base
        self.account_data["_zoho_sign_base"] = sign_base.rstrip("/")

        if self.account_data.get("_zoho_dc_logged") != dc_label:
            self.log(
                f"Zoho DC: {dc_label} | Accounts: {accounts_base} | "
                f"Sign: {self.account_data['_zoho_sign_base']}"
            )
            self.account_data["_zoho_dc_logged"] = dc_label

    def get_sign_api_base(self):
        return self.account_data.get("_zoho_sign_base", ZOHO_DEFAULT_SIGN_BASE)

    def get_access_token(self):
        params = self._token_refresh_params()
        proxies = self.get_proxy_dict()
        errors = []
        self._last_token_error = None

        for dc_label, accounts_base in build_accounts_try_order(self.account_data):
            try:
                res = requests.post(
                    f"{accounts_base}/oauth/v2/token",
                    params=params,
                    proxies=proxies,
                    timeout=15,
                )
                data = res.json() if res.text else {}
                if res.status_code == 200 and data.get("access_token"):
                    self._store_zoho_region(dc_label, accounts_base, data)
                    return data["access_token"]
                err = data.get("error") or res.text[:160]
                errors.append(f"{dc_label}: {err}")
                if err in FATAL_TOKEN_ERRORS:
                    self._last_token_error = err
                    break
            except Exception as e:
                errors.append(f"{dc_label}: {e}")

        if errors:
            self.log(f"Token renew failed: {' | '.join(errors[:4])}")

        if self._last_token_error == "inactive_client":
            self.auth_failed_permanently = True
            self.log(
                "OAuth client INACTIVE — regenerate tokens in api-console using the SAME dc/VPN "
                "as account signup (see CSV dc column)."
            )
        return None

    def interruptible_sleep(self, seconds):
        for _ in range(max(0, seconds)):
            if not self.is_running:
                return False
            time.sleep(1)
        return True

    def execute_single_send(self, send_no, pdf_path, emails, notes):
        access_token = self.get_access_token()
        if not access_token:
            return False

        base_url = f"{self.get_sign_api_base()}/api/v1/requests"
        headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}
        proxies = self.get_proxy_dict()

        recipients_payload = []
        for i, email_addr in enumerate(emails):
            recipients_payload.append(
                {
                    "recipient_name": f"Signer {i + 1}",
                    "recipient_email": email_addr.strip(),
                    "action_type": "SIGN",
                    "signing_order": i + 1,
                    "verify_recipient": True,
                    "verification_type": "EMAIL",
                }
            )

        payload_create = {
            "requests": {
                "request_name": f"Invoice - {os.path.basename(pdf_path)}",
                "notes": notes,
                "is_sequential": False,
                "actions": recipients_payload,
            }
        }

        self.log(f"Send #{send_no} | PDF: {os.path.basename(pdf_path)} | Note: {notes[:60]}{'...' if len(notes) > 60 else ''}")
        self.log(f"Emails: {', '.join(emails)}")

        try:
            with open(pdf_path, "rb") as f:
                response = requests.post(
                    base_url,
                    headers=headers,
                    data={"data": json.dumps(payload_create)},
                    files={"file": (os.path.basename(pdf_path), f, "application/pdf")},
                    proxies=proxies,
                    timeout=120,
                )
        except Exception as e:
            self.log(f"Upload error: {e}")
            return False

        if response.status_code not in (200, 201) or response.json().get("status") == "failure":
            self.log(f"Draft failed: {response.text}")
            return False

        res_json = response.json()
        request_id = res_json["requests"]["request_id"]
        actions_from_api = res_json["requests"]["actions"]
        document_id = res_json["requests"]["document_ids"][0]["document_id"]
        self.log(f"Draft OK. Request ID: {request_id}")

        if not self.is_running:
            return False
        time.sleep(2)

        updated_actions = []
        for i, action in enumerate(actions_from_api):
            pos = SIGNATURE_FIELDS[i if i < len(SIGNATURE_FIELDS) else 0]
            updated_actions.append(
                {
                    "action_id": action["action_id"],
                    "recipient_name": action["recipient_name"],
                    "recipient_email": action["recipient_email"],
                    "action_type": action["action_type"],
                    "fields": {
                        "image_fields": [
                            {
                                "field_name": f"Signature_{i + 1}",
                                "field_label": "Signature",
                                "field_type_name": "Signature",
                                "document_id": document_id,
                                "action_id": action["action_id"],
                                "is_mandatory": True,
                                "page_no": pos["page_no"],
                                "x_coord": pos["x_coord"],
                                "y_coord": pos["y_coord"],
                                "abs_width": pos["abs_width"],
                                "abs_height": pos["abs_height"],
                                "is_resizable": True,
                                "is_draggable": True,
                            }
                        ]
                    },
                }
            )

        payload_update = {
            "requests": {
                "request_name": f"Invoice - {os.path.basename(pdf_path)}",
                "notes": notes,
                "actions": updated_actions,
            }
        }

        update_response = requests.put(
            f"{base_url}/{request_id}",
            headers=headers,
            data={"data": json.dumps(payload_update)},
            proxies=proxies,
            timeout=120,
        )

        if update_response.status_code not in (200, 201) or update_response.json().get("status") == "failure":
            self.log(f"Field placement failed: {update_response.text}")
            return False

        if not self.is_running:
            return False
        time.sleep(1)

        send_response = requests.post(
            f"{base_url}/{request_id}/submit",
            headers=headers,
            data={"data": json.dumps({"requests": {}})},
            proxies=proxies,
            timeout=120,
        )

        if send_response.status_code in (200, 201) and send_response.json().get("status") != "failure":
            self.log(f"Send #{send_no} success!")
            self.signals.send_success_signal.emit(len(emails))
            return True

        self.log(f"Submit failed: {send_response.text}")
        return False

    @pyqtSlot()
    def run(self):
        if not self.is_running:
            self.signals.finished.emit(self.account_data["name"])
            return

        self.signals.started.emit(self.account_data["name"])
        sends_per_account = self.config["sends_per_account"]
        send_interval = self.config["send_interval"]

        emails_per_send = self.resource_manager.emails_per_send
        self.log(
            f"Started | Connection: {self.get_connection_label()} | "
            f"Emails/send: {emails_per_send} | Target sends: {sends_per_account} | Interval: {send_interval}s"
        )

        success_count = 0
        for send_no in range(1, sends_per_account + 1):
            if not self.is_running:
                break

            resources = self.resource_manager.allocate_send_resources()
            if resources is None:
                self.log("Out of emails in file - stopping worker")
                break

            self.signals.resources_changed.emit()
            pdf_path, emails = resources
            notes = self.resource_manager.pick_random_note()

            if self.execute_single_send(send_no, pdf_path, emails, notes):
                success_count += 1
            elif self.auth_failed_permanently:
                self.log("Stopping worker — fix OAuth credentials in CSV.")
                break

            if send_no < sends_per_account and self.is_running:
                self.log(f"Waiting {send_interval}s before next send...")
                if not self.interruptible_sleep(send_interval):
                    break

        self.log(f"Finished | Successful sends: {success_count}/{sends_per_account}")
        self.signals.finished.emit(self.account_data["name"])


class ResourceManager:
    """PDF pool (random, not cut) + emails cut from file + notes random."""

    def __init__(self, pdf_files_list, emails_list, notes_list, email_file_path, emails_per_send=3):
        self.pdf_files_list = pdf_files_list
        self.emails_list = emails_list
        self.notes_list = notes_list
        self.email_file_path = email_file_path
        self.emails_per_send = max(1, min(3, emails_per_send))

    def _persist_emails_to_file(self):
        if not self.email_file_path:
            return
        with open(self.email_file_path, "w", encoding="utf-8") as f:
            if self.emails_list:
                f.write("\n".join(self.emails_list) + "\n")
            else:
                f.write("")

    def allocate_send_resources(self):
        file_lock.lock()
        try:
            n = self.emails_per_send
            if not self.pdf_files_list or len(self.emails_list) < n:
                return None
            pdf_path = random.choice(self.pdf_files_list)
            emails = [self.emails_list.pop(0) for _ in range(n)]
            self._persist_emails_to_file()
            return pdf_path, emails
        finally:
            file_lock.unlock()

    def pick_random_note(self):
        return random.choice(self.notes_list)

    def pending_sends_possible(self):
        file_lock.lock()
        try:
            return len(self.emails_list) // self.emails_per_send
        finally:
            file_lock.unlock()


class InvoiceAutomationApp(QWidget):

    def __init__(self):
        super().__init__()
        self.threadpool = QThreadPool()
        self.active_workers = []
        self.active_threads_count = 0
        self.is_automation_running = False
        self.resource_manager = None
        self.total_emails_sent = 0

        self.accounts_list = []
        self.proxies_list = []
        self.emails_list = []
        self.pdf_files_list = []
        self.notes_list = []
        self.email_file_path = None

        self.init_ui()

    def _style_spinbox(self, spinbox):
        spinbox.setMinimumHeight(42)
        spinbox.setStyleSheet(
            "QSpinBox { background-color: #1e1e1e; color: #eee; padding: 4px 10px; "
            "border: 1px solid #333; border-radius: 4px; min-width: 90px; font-size: 13px; }"
            "QSpinBox:focus { border-color: #0078D4; }"
        )

    def _white_standard_icon(self, standard_pixmap):
        pixmap = self.style().standardPixmap(standard_pixmap)
        tinted = QPixmap(pixmap.size())
        tinted.fill(Qt.GlobalColor.transparent)
        painter = QPainter(tinted)
        painter.drawPixmap(0, 0, pixmap)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(tinted.rect(), QColor("#ffffff"))
        painter.end()
        return QIcon(tinted)

    def _configure_upload_button(self, button, label, standard_pixmap, accent="#0078D4", hover="#1a8ae6"):
        button.setText(label)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFixedHeight(62)
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        button.setIcon(self._white_standard_icon(standard_pixmap))
        button.setIconSize(QSize(22, 22))
        button.setStyleSheet(
            f"QPushButton {{ background-color: {accent}; color: #fff; font-size: 14px; font-weight: 600; "
            f"padding: 6px 12px; border: none; border-radius: 6px; text-align: left; }}"
            f"QPushButton:hover {{ background-color: {hover}; }}"
        )

    def _make_upload_item(self, title, button, status_label, accent="#0078D4", hover="#1a8ae6"):
        wrap = QWidget()
        wrap.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        title_lbl = QLabel(title)
        title_lbl.setStyleSheet("color: #888; font-size: 12px; font-weight: 700; letter-spacing: 0.5px;")
        layout.addWidget(title_lbl)
        layout.addWidget(button)

        status_label.setStyleSheet("color: #999; font-size: 13px;")
        status_label.setWordWrap(True)
        status_label.setMinimumHeight(20)
        status_label.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(status_label)
        return wrap

    def _make_setting_item(self, label_text, spinbox):
        wrap = QWidget()
        row = QHBoxLayout(wrap)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)

        lbl = QLabel(label_text)
        lbl.setStyleSheet("color: #bbb; font-size: 13px; font-weight: 500;")
        lbl.setMinimumWidth(110)
        row.addWidget(lbl)
        row.addWidget(spinbox)
        return wrap

    def init_ui(self):
        self.setWindowTitle("Zoho Sign Automation")
        self.setMinimumSize(1000, 700)
        self.resize(1280, 820)
        self.setStyleSheet(
            "QWidget { background-color: #0d0d0d; color: #e8e8e8; font-family: 'Segoe UI', sans-serif; font-size: 12px; }"
            "QGroupBox { font-weight: 600; font-size: 13px; color: #888; border: 1px solid #252525; "
            "border-radius: 6px; margin-top: 12px; padding: 12px 14px 14px 14px; background-color: #121212; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #0078D4; "
            "font-size: 13px; font-weight: 700; }"
        )

        root_layout = QVBoxLayout()
        root_layout.setContentsMargins(16, 12, 16, 12)
        root_layout.setSpacing(0)

        top_panel = QWidget()
        top_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        top_layout = QVBoxLayout(top_panel)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(10)

        header_row = QHBoxLayout()
        title = QLabel("Zoho Sign Automation")
        title.setStyleSheet("font-size: 18px; font-weight: 700; color: #fff;")
        subtitle = QLabel("Upload  >  Configure  >  Start")
        subtitle.setStyleSheet("font-size: 11px; color: #666;")
        header_row.addWidget(title)
        header_row.addSpacing(12)
        header_row.addWidget(subtitle)
        header_row.addStretch()
        top_layout.addLayout(header_row)

        upload_group = QGroupBox("Data Sources")
        upload_group.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        upload_grid = QGridLayout()
        upload_grid.setHorizontalSpacing(12)
        upload_grid.setVerticalSpacing(6)
        upload_grid.setContentsMargins(8, 10, 8, 10)
        for col in range(5):
            upload_grid.setColumnStretch(col, 1)

        self.btn_accounts = QPushButton()
        self._configure_upload_button(
            self.btn_accounts,
            "Upload Accounts (CSV)",
            QStyle.StandardPixmap.SP_FileDialogDetailedView,
        )
        self.btn_accounts.clicked.connect(self.load_accounts)
        self.lbl_accounts_status = QLabel("Not loaded")

        self.btn_proxy = QPushButton()
        self._configure_upload_button(
            self.btn_proxy,
            "Upload Proxies (TXT)",
            QStyle.StandardPixmap.SP_DriveNetIcon,
            "#5c6bc0",
            "#6f7fd2",
        )
        self.btn_proxy.clicked.connect(self.load_proxies)
        self.lbl_proxy_status = QLabel("Direct IP")

        self.btn_emails = QPushButton()
        self._configure_upload_button(
            self.btn_emails,
            "Upload Emails (TXT)",
            QStyle.StandardPixmap.SP_DialogOpenButton,
        )
        self.btn_emails.clicked.connect(self.load_emails)
        self.lbl_emails_status = QLabel("Not loaded")

        self.btn_pdf_folder = QPushButton()
        self._configure_upload_button(
            self.btn_pdf_folder,
            "Select PDF Folder",
            QStyle.StandardPixmap.SP_DirIcon,
            "#E87722",
            "#f08a35",
        )
        self.btn_pdf_folder.clicked.connect(self.load_pdf_folder)
        self.lbl_pdf_status = QLabel("Not loaded")

        self.btn_notes = QPushButton()
        self._configure_upload_button(
            self.btn_notes,
            "Upload Notes (TXT/CSV)",
            QStyle.StandardPixmap.SP_FileDialogContentsView,
            "#00897B",
            "#009688",
        )
        self.btn_notes.clicked.connect(self.load_notes)
        self.lbl_notes_status = QLabel("Not loaded")

        upload_grid.addWidget(
            self._make_upload_item("ACCOUNTS", self.btn_accounts, self.lbl_accounts_status), 0, 0
        )
        upload_grid.addWidget(
            self._make_upload_item("PROXIES", self.btn_proxy, self.lbl_proxy_status, "#5c6bc0", "#6f7fd2"), 0, 1
        )
        upload_grid.addWidget(
            self._make_upload_item("EMAILS", self.btn_emails, self.lbl_emails_status), 0, 2
        )
        upload_grid.addWidget(
            self._make_upload_item("PDF FILES", self.btn_pdf_folder, self.lbl_pdf_status, "#E87722", "#f08a35"), 0, 3
        )
        upload_grid.addWidget(
            self._make_upload_item("NOTES", self.btn_notes, self.lbl_notes_status, "#00897B", "#009688"), 0, 4
        )
        upload_group.setLayout(upload_grid)
        top_layout.addWidget(upload_group, stretch=1)

        settings_group = QGroupBox("Settings")
        settings_group.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        settings_outer = QVBoxLayout()
        settings_outer.setContentsMargins(10, 12, 10, 12)
        settings_outer.addStretch(1)

        settings_row = QHBoxLayout()
        settings_row.setSpacing(28)

        self.input_threads = QSpinBox()
        self.input_threads.setRange(1, 20)
        self.input_threads.setValue(3)
        self._style_spinbox(self.input_threads)

        self.input_sends_per_account = QSpinBox()
        self.input_sends_per_account.setRange(1, 1000)
        self.input_sends_per_account.setValue(5)
        self._style_spinbox(self.input_sends_per_account)

        self.input_send_interval = QSpinBox()
        self.input_send_interval.setRange(0, 3600)
        self.input_send_interval.setValue(30)
        self.input_send_interval.setSuffix("s")
        self._style_spinbox(self.input_send_interval)

        self.input_emails_per_send = QSpinBox()
        self.input_emails_per_send.setRange(1, 3)
        self.input_emails_per_send.setValue(3)
        self.input_emails_per_send.setToolTip(
            "How many emails to cut from email.txt per send (1, 2, or 3 signers)."
        )
        self._style_spinbox(self.input_emails_per_send)
        self.input_emails_per_send.valueChanged.connect(self._on_emails_per_send_changed)

        settings_row.addWidget(self._make_setting_item("Threads", self.input_threads))
        settings_row.addWidget(self._make_setting_item("Emails / Send", self.input_emails_per_send))
        settings_row.addWidget(self._make_setting_item("Send Repeats", self.input_sends_per_account))
        settings_row.addWidget(self._make_setting_item("Interval", self.input_send_interval))
        settings_row.addStretch()
        settings_outer.addLayout(settings_row)
        settings_outer.addStretch(1)
        settings_group.setLayout(settings_outer)
        top_layout.addWidget(settings_group, stretch=2)

        control_bar = QWidget()
        control_bar.setStyleSheet(
            "QWidget { background-color: #141414; border: 1px solid #282828; border-radius: 6px; }"
        )
        control_bar.setMinimumHeight(64)
        control_row = QHBoxLayout(control_bar)
        control_row.setContentsMargins(16, 12, 16, 12)
        control_row.setSpacing(10)

        self.lbl_status = QLabel("Active Threads: 0")
        self.lbl_status.setStyleSheet(
            "color: #2ecc71; font-size: 14px; font-weight: 600; padding: 4px 12px; "
            "background: #1a2a1a; border: 1px solid #2d4a2d; border-radius: 4px;"
        )

        self.lbl_total_emails = QLabel("Total Emails Sent: 0")
        self.lbl_total_emails.setStyleSheet(
            "color: #2ecc71; font-size: 14px; font-weight: 600; padding: 4px 12px; "
            "background: #1a2a1a; border: 1px solid #2d4a2d; border-radius: 4px;"
        )

        self.btn_start = QPushButton("Start")
        self.btn_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_start.setFixedSize(130, 42)
        self.btn_start.setStyleSheet(
            "QPushButton { background-color: #28a745; color: white; font-weight: 800; font-size: 18px; "
            "border: none; border-radius: 4px; }"
            "QPushButton:hover { background-color: #23923d; }"
            "QPushButton:disabled { background-color: #1a3a1f; color: #555; }"
        )
        self.btn_start.clicked.connect(self.start_automation)

        self.btn_stop = QPushButton("Stop")
        self.btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_stop.setFixedSize(130, 42)
        self.btn_stop.setStyleSheet(
            "QPushButton { background-color: #dc3545; color: white; font-weight: 800; font-size: 18px; "
            "border: none; border-radius: 4px; }"
            "QPushButton:hover { background-color: #c82333; }"
            "QPushButton:disabled { background-color: #3a1518; color: #555; }"
        )
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_automation)

        control_row.addWidget(self.lbl_status)
        control_row.addWidget(self.lbl_total_emails)
        control_row.addStretch()
        control_row.addWidget(self.btn_start)
        control_row.addWidget(self.btn_stop)
        top_layout.addWidget(control_bar)

        log_panel = QWidget()
        log_layout = QVBoxLayout(log_panel)
        log_layout.setContentsMargins(0, 8, 0, 0)
        log_layout.setSpacing(6)

        log_header = QHBoxLayout()
        log_title = QLabel("Live Logs")
        log_title.setStyleSheet("font-size: 15px; font-weight: 800; color: #888;")
        log_header.addWidget(log_title)
        log_header.addStretch()

        self.btn_clear_logs = QPushButton("Clear Logs")
        self.btn_clear_logs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_logs.setFixedSize(77, 28)
        self.btn_clear_logs.setStyleSheet(
            "QPushButton { background-color: #222; color: #aaa; font-size: 15px; border: 1px solid #333; border-radius: 3px; }"
            "QPushButton:hover { background-color: #2a2a2a; color: #ddd; }"
        )
        self.btn_clear_logs.clicked.connect(self.clear_system_logs)
        log_header.addWidget(self.btn_clear_logs)
        log_layout.addLayout(log_header)

        self.log_viewer = QPlainTextEdit()
        self.log_viewer.setReadOnly(True)
        self.log_viewer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.log_viewer.setStyleSheet(
            "QPlainTextEdit { background-color: #080808; color: #2ecc71; "
            "font-family: Consolas, monospace; font-size: 11px; "
            "border: 1px solid #222; border-radius: 4px; padding: 8px; }"
        )
        log_layout.addWidget(self.log_viewer)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(5)
        self.splitter.setStyleSheet("QSplitter::handle { background-color: #2a2a2a; }")
        self.splitter.addWidget(top_panel)
        self.splitter.addWidget(log_panel)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([492, 328])

        root_layout.addWidget(self.splitter, stretch=1)
        self.setLayout(root_layout)

    def clear_system_logs(self):
        self.log_viewer.clear()

    def load_notes(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Notes File",
            "",
            "Notes Files (*.txt *.csv);;Text Files (*.txt);;CSV Files (*.csv)",
        )
        if not file_path:
            return

        self.notes_list = []
        try:
            if file_path.lower().endswith(".csv"):
                with open(file_path, mode="r", encoding="utf-8-sig") as f:
                    reader = csv.DictReader(f)
                    if reader.fieldnames:
                        headers = [h.strip().lower() for h in reader.fieldnames if h]
                        note_col = None
                        for candidate in ("note", "notes", "message", "text", "content"):
                            if candidate in headers:
                                note_col = reader.fieldnames[headers.index(candidate)]
                                break

                        if note_col:
                            for row in reader:
                                note = row.get(note_col, "").strip()
                                if note:
                                    self.notes_list.append(note)
                        else:
                            f.seek(0)
                            plain_reader = csv.reader(f)
                            next(plain_reader, None)
                            for row in plain_reader:
                                if row and row[0].strip():
                                    self.notes_list.append(row[0].strip())
                    else:
                        f.seek(0)
                        for row in csv.reader(f):
                            if row and row[0].strip():
                                self.notes_list.append(row[0].strip())
            else:
                with open(file_path, mode="r", encoding="utf-8-sig") as f:
                    self.notes_list = [line.strip() for line in f if line.strip()]

            if not self.notes_list:
                raise ValueError("No notes found in file")

            self.lbl_notes_status.setText(f"{len(self.notes_list)} notes loaded | random | not cut")
            self.append_log(f"Notes loaded: {len(self.notes_list)} (random, static pool)")
        except Exception as e:
            self.notes_list = []
            self.lbl_notes_status.setText("Error reading notes file")
            self.append_log(f"Notes file error: {e}")

    def load_accounts(self):
        file_path, _ = QFileDialog.getOpenFileName(self, "Open Accounts CSV", "", "CSV Files (*.csv)")
        if not file_path:
            return

        self.accounts_list = []
        try:
            with open(file_path, mode="r", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                if not reader.fieldnames:
                    raise ValueError("CSV header row missing")

                required = {"account_name", "client_id", "client_secret", "refresh_token"}
                headers = {h.strip() for h in reader.fieldnames if h}
                if not required.issubset(headers):
                    raise ValueError(f"CSV must contain columns: {', '.join(sorted(required))}")

                for row in reader:
                    account = {
                        "name": row["account_name"].strip(),
                        "client_id": row["client_id"].strip(),
                        "client_secret": row["client_secret"].strip(),
                        "refresh_token": row["refresh_token"].strip(),
                    }
                    dc = dc_from_row(row)
                    if dc:
                        account["dc"] = dc
                        account["location"] = dc
                    if "accounts_domain" in headers and row.get("accounts_domain", "").strip():
                        account["accounts_domain"] = row["accounts_domain"].strip()
                    self.accounts_list.append(account)

            if not self.accounts_list:
                raise ValueError("No account rows found in CSV")

            self.lbl_accounts_status.setText(f"{len(self.accounts_list)} accounts loaded | static")
            self.append_log(f"Accounts loaded: {len(self.accounts_list)}")
        except Exception as e:
            self.accounts_list = []
            self.lbl_accounts_status.setText("Error reading CSV")
            self.append_log(f"Accounts CSV error: {e}")

    def load_proxies(self):
        file_path, _ = QFileDialog.getOpenFileName(self, "Open Proxies TXT", "", "Text Files (*.txt)")
        if not file_path:
            return

        try:
            with open(file_path, mode="r", encoding="utf-8-sig") as f:
                self.proxies_list = [line.strip() for line in f if line.strip()]
            if not self.proxies_list:
                raise ValueError("Proxy file is empty")

            self.lbl_proxy_status.setText(f"{len(self.proxies_list)} proxies loaded | static")
            self.append_log(f"Proxies loaded: {len(self.proxies_list)}")
        except Exception as e:
            self.proxies_list = []
            self.lbl_proxy_status.setText("No proxy loaded - using Computer IP")
            self.append_log(f"Proxy file error: {e}")

    def _emails_per_send(self):
        return self.input_emails_per_send.value()

    def _refresh_emails_status_label(self):
        n = self._emails_per_send()
        if not self.emails_list:
            if self.email_file_path:
                self.lbl_emails_status.setText("Remaining in file: 0 emails")
            return
        if self.email_file_path:
            sends_left = len(self.emails_list) // n
            self.lbl_emails_status.setText(
                f"Remaining: {len(self.emails_list)} emails | cut {n}/send | ~{sends_left} sends left"
            )
        else:
            self.lbl_emails_status.setText(f"{len(self.emails_list)} emails | cut {n}/send")

    def _on_emails_per_send_changed(self):
        self._refresh_emails_status_label()

    def load_emails(self):
        file_path, _ = QFileDialog.getOpenFileName(self, "Open Emails TXT", "", "Text Files (*.txt)")
        if not file_path:
            return

        try:
            with open(file_path, mode="r", encoding="utf-8-sig") as f:
                self.emails_list = [line.strip() for line in f if line.strip()]
            if not self.emails_list:
                raise ValueError("Email file is empty")

            self.email_file_path = file_path
            self._refresh_emails_status_label()
            self.append_log(f"Emails loaded: {len(self.emails_list)} (will remove from file when used)")
        except Exception as e:
            self.emails_list = []
            self.email_file_path = None
            self.lbl_emails_status.setText("Error reading Emails")
            self.append_log(f"Email file error: {e}")

    def load_pdf_folder(self):
        folder_path = QFileDialog.getExistingDirectory(self, "Select PDF Folder")
        if not folder_path:
            return

        pdf_names = sorted(f for f in os.listdir(folder_path) if f.lower().endswith(".pdf"))
        self.pdf_files_list = [os.path.join(folder_path, name) for name in pdf_names]

        if not self.pdf_files_list:
            self.lbl_pdf_status.setText("No PDF files found in folder")
            self.append_log("PDF folder selected but no PDF files found")
            return

        self.lbl_pdf_status.setText(
            f"{len(self.pdf_files_list)} PDFs | random pick (not cut)"
        )
        self.append_log(
            f"PDFs loaded: {len(self.pdf_files_list)} (random per send, files stay in folder)"
        )

    def append_log(self, text):
        self.log_viewer.appendPlainText(f"[{time.strftime('%X')}] {text}")

    def update_queue_labels(self):
        if self.pdf_files_list:
            self.lbl_pdf_status.setText(
                f"{len(self.pdf_files_list)} PDFs | random pick (not cut)"
            )
        if self.emails_list or self.email_file_path:
            self._refresh_emails_status_label()
        if self.proxies_list:
            self.lbl_proxy_status.setText(f"Proxies available: {len(self.proxies_list)}")
        else:
            self.lbl_proxy_status.setText("No proxy - using Computer IP")
        if self.accounts_list:
            self.lbl_accounts_status.setText(f"Accounts available: {len(self.accounts_list)}")
        if self.notes_list:
            self.lbl_notes_status.setText(f"Notes pool: {len(self.notes_list)} (random, not cut)")

    def update_status_labels(self):
        if self.active_threads_count > 0:
            self.lbl_status.setText(f"Running... | Active Threads: {self.active_threads_count}")
        else:
            self.lbl_status.setText("Active Threads: 0")
        self.lbl_total_emails.setText(f"Total Emails Sent: {self.total_emails_sent}")

    def on_send_success(self, email_count):
        file_lock.lock()
        try:
            self.total_emails_sent += email_count
        finally:
            file_lock.unlock()
        self.lbl_total_emails.setText(f"Total Emails Sent: {self.total_emails_sent}")

    def start_automation(self):
        if not self.accounts_list:
            self.append_log("Error: Account CSV not uploaded")
            return
        if not self.pdf_files_list:
            self.append_log("Error: PDF folder is empty or not loaded")
            return
        if not self.email_file_path:
            self.append_log("Error: Email TXT file not uploaded")
            return
        if not self.emails_list:
            self.append_log("Error: Email list is empty")
            return
        emails_per_send = self._emails_per_send()
        if len(self.emails_list) < emails_per_send:
            self.append_log(
                f"Error: At least {emails_per_send} email(s) required (Emails / Send setting)"
            )
            return
        if not self.notes_list:
            self.append_log("Error: Notes file not uploaded")
            return

        sends_per_account = self.input_sends_per_account.value()
        send_interval = self.input_send_interval.value()
        max_threads = self.input_threads.value()

        self.resource_manager = ResourceManager(
            self.pdf_files_list,
            self.emails_list,
            self.notes_list,
            self.email_file_path,
            emails_per_send,
        )

        possible_sends = self.resource_manager.pending_sends_possible()
        if possible_sends == 0:
            self.append_log(
                f"Error: Not enough emails in file (need at least {emails_per_send} per send)"
            )
            return

        self.is_automation_running = True
        self.active_workers = []
        self.total_emails_sent = 0
        self.lbl_total_emails.setText("Total Emails Sent: 0")

        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.btn_start.setVisible(True)
        self.btn_stop.setVisible(True)
        self.lbl_status.setText("Running... | Active Threads: 0")
        self.lbl_total_emails.setText("Total Emails Sent: 0")
        self.threadpool.setMaxThreadCount(max_threads)

        worker_count = min(max_threads, len(self.accounts_list))
        config = {
            "sends_per_account": sends_per_account,
            "send_interval": send_interval,
        }

        proxy_mode = f"{len(self.proxies_list)} proxies" if self.proxies_list else "Computer IP (Direct)"
        notes_mode = f"{len(self.notes_list)} random notes"
        self.append_log(
            f"Automation started | Workers: {worker_count} | Emails/Send: {emails_per_send} | "
            f"Sends Per Account: {sends_per_account} | Interval: {send_interval}s | "
            f"Connection: {proxy_mode} | Notes: {notes_mode}"
        )

        for worker_idx in range(worker_count):
            account = self.accounts_list[worker_idx % len(self.accounts_list)]
            proxy = self.proxies_list[worker_idx % len(self.proxies_list)] if self.proxies_list else None

            self.append_log(
                f"Worker #{worker_idx + 1} -> Account: {account['name']} | "
                f"Proxy: {proxy or 'Computer IP (Direct)'}"
            )

            worker = ZohoAutomationWorker(
                worker_idx + 1,
                account,
                proxy,
                config,
                self.resource_manager,
            )
            worker.signals.log_signal.connect(self.append_log)
            worker.signals.started.connect(self.on_worker_started)
            worker.signals.finished.connect(self.on_worker_finished)
            worker.signals.send_success_signal.connect(self.on_send_success)
            worker.signals.resources_changed.connect(self.update_queue_labels)
            self.active_workers.append(worker)
            self.threadpool.start(worker)

    def on_worker_started(self, name):
        self.active_threads_count += 1
        self.update_status_labels()
        self.btn_stop.setEnabled(True)

    def on_worker_finished(self, name):
        self.active_threads_count -= 1
        self.update_status_labels()
        self.update_queue_labels()

        if self.active_threads_count == 0:
            self.is_automation_running = False
            self.append_log("All workers finished.")
            self.update_status_labels()
            self.btn_start.setEnabled(True)
            self.btn_stop.setEnabled(False)

    def stop_automation(self):
        if not self.is_automation_running:
            return

        self.is_automation_running = False
        self.append_log("Stop requested. Workers will halt after current step.")
        for worker in self.active_workers:
            worker.is_running = False

        if self.active_threads_count == 0:
            self.btn_start.setEnabled(True)
            self.btn_stop.setEnabled(False)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    ex = InvoiceAutomationApp()
    ex.show()
    sys.exit(app.exec())
