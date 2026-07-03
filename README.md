# Zoho Sign Mass Automation Tool 🚀

A high-performance, multi-threaded desktop application built with **Python** and **PySide6** (Qt) designed to fully automate mass document-signing workflows via the Zoho Sign API. This tool eliminates the constraints of manual single-threaded processing, enabling concurrent handling of hundreds of accounts and thousands of signature requests.

---

## 📸 Application Preview

![Dashboard View](assets/dashboard.png)

---

## ✨ Core Features

*   **Mass Account Support (CSV):** Easily upload and switch through 100+ Zoho API accounts simultaneously.
*   **Parallel Multi-Threading:** Built on top of a dynamic `QThreadPool` architecture, processing multiple separate accounts and operations concurrently without locking up the UI.
*   **Secure Proxy Integration (TXT):** Avoids IP rate limiting and temporary blocks by routing individual thread traffic through custom residential proxies.
*   **Automated Data Management:** 
    *   Intelligent email trimmer (auto-cuts 3 recipients per loop for specific workflows).
    *   Random note pool allocation and synchronized source PDF selections.
*   **Real-Time Live Logs:** Features an embedded dark-themed monitoring console that displays verbose API logs and live runtime statistics.

---

## 🛠️ Built With

*   **Core Logic:** Python 3
*   **GUI Framework:** PySide6 (Qt for Python)
*   **API Interactions:** Requests (OAuth2 Token Management & REST APIs)
*   **Styles:** Custom QSS (Qt Style Sheets) for a sleek dark user interface.

---

## 🚀 Getting Started

### 1. Prerequisites
Make sure you have Python installed on your system.

### 2. Installation
Clone the repository and install the required dependencies inside a virtual environment:

```bash
# Clone the repository
git clone [https://github.com/your-username/zoho-sign-automation-desktop.git](https://github.com/your-username/zoho-sign-automation-desktop.git)
cd zoho-sign-automation-desktop

# Create and activate virtual environment
python -m venv venv
# On Windows:
venv\Scripts\activate
# On macOS/Linux:
source venv/bin/activate

# Install dependencies
pip install PySide6 requests