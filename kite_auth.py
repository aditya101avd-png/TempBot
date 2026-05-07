"""
kite_auth.py — Run this ONCE every trading day before starting the system.

Flow:
  1. Opens Kite login URL in your browser
  2. You log in → Kite redirects to localhost:5000/?request_token=XXXX
  3. This script catches the redirect, exchanges for access_token
  4. Writes KITE_ACCESS_TOKEN to your .env file automatically

Usage:
  python kite_auth.py

After it completes, start the system:
  python main.py
"""
import os
import re
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv, set_key
from kiteconnect import KiteConnect

load_dotenv()

API_KEY = os.getenv("KITE_API_KEY", "")
API_SECRET = os.getenv("KITE_API_SECRET", "")
ENV_FILE = ".env"
REDIRECT_PORT = 5000

if not API_KEY or not API_SECRET:
    print("❌  KITE_API_KEY and KITE_API_SECRET must be set in .env")
    sys.exit(1)

kite = KiteConnect(api_key=API_KEY)
_request_token = None


class CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        global _request_token
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)

        if "request_token" in params:
            _request_token = params["request_token"][0]
            self.send_response(200)
            self.send_header("Content-type", "text/html")
            self.end_headers()
            self.wfile.write(b"""
                <html><body style="font-family:monospace;background:#0a0a0f;color:#22c55e;
                       display:flex;align-items:center;justify-content:center;height:100vh;margin:0">
                  <div style="text-align:center">
                    <div style="font-size:48px">&#10003;</div>
                    <h2>Auth successful — you can close this tab.</h2>
                    <p style="color:#6b7280">Return to your terminal.</p>
                  </div>
                </body></html>
            """)
        else:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"Missing request_token")

    def log_message(self, format, *args):
        pass   # silence server logs


def run():
    global _request_token

    login_url = kite.login_url()
    print("\n" + "=" * 60)
    print("  KITE DAILY AUTH")
    print("=" * 60)
    print(f"\n  Opening login URL in browser...")
    print(f"  {login_url}\n")
    print("  If browser doesn't open, paste the URL manually.")
    print("  After login, Kite will redirect to localhost:5000")
    print("=" * 60 + "\n")

    webbrowser.open(login_url)

    # Start one-shot HTTP server to catch the redirect
    server = HTTPServer(("localhost", REDIRECT_PORT), CallbackHandler)
    server.timeout = 120   # 2 min to complete login
    print("  Waiting for Kite redirect (2 min timeout)...")
    server.handle_request()   # handles exactly one request then stops

    if not _request_token:
        print("❌  No request_token received. Did you complete login?")
        sys.exit(1)

    print(f"  ✓  request_token received")

    # Exchange for access token
    try:
        data = kite.generate_session(_request_token, api_secret=API_SECRET)
        access_token = data["access_token"]
        user_name = data.get("user_name", "")
        print(f"  ✓  Access token generated for: {user_name}")
    except Exception as e:
        print(f"❌  Failed to generate session: {e}")
        sys.exit(1)

    # Write to .env
    if not os.path.exists(ENV_FILE):
        # Create .env from example if it doesn't exist
        if os.path.exists(".env.example"):
            import shutil
            shutil.copy(".env.example", ENV_FILE)
            print("  ✓  Created .env from .env.example")
        else:
            open(ENV_FILE, "w").close()

    set_key(ENV_FILE, "KITE_ACCESS_TOKEN", access_token)
    print(f"  ✓  KITE_ACCESS_TOKEN written to {ENV_FILE}")

    # Validate by fetching profile
    kite.set_access_token(access_token)
    try:
        profile = kite.profile()
        print(f"\n  ✅  Auth complete!")
        print(f"      User    : {profile['user_name']}")
        print(f"      Email   : {profile['email']}")
        print(f"      Broker  : {profile['broker']}")
        print(f"\n  Run  →  python main.py\n")
    except Exception as e:
        print(f"⚠️   Token saved but profile fetch failed: {e}")
        print("  You can still try running main.py\n")


if __name__ == "__main__":
    run()
