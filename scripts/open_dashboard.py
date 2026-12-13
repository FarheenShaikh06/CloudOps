"""Open a one-use authenticated local dashboard without printing credentials."""
import argparse
from pathlib import Path
import sys
import webbrowser

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.runtime_support import admin_token
from scripts import manage


def main():
    manage.require_owner()
    parser=argparse.ArgumentParser()
    parser.add_argument("--dev",action="store_true")
    parser.add_argument("--no-open",action="store_true")
    args=parser.parse_args()
    with httpx.Client(trust_env=False,timeout=10) as client:
        response=client.post("http://127.0.0.1:18083/api/v1/auth/tickets",headers={"Authorization":"Bearer "+admin_token()})
        response.raise_for_status()
        ticket=response.json()["ticket"]
    url=("http://127.0.0.1:5173/" if args.dev else "http://127.0.0.1:18083/")+"#ticket="+ticket
    (ROOT/"work/dashboard-login.url").write_text(url)
    if not args.no_open:
        webbrowser.open(url)
    print("Prepared a one-use local dashboard session. Credential omitted; ticket expires in sixty seconds.")


if __name__=="__main__":
    main()
