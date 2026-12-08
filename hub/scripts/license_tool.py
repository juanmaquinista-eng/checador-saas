"""CANE-IT license tool (command line). The everyday tool is «Emisor de licencias CANE-IT» (vendor/emisor-licencias.html).

    python scripts/license_tool.py genkey
        Creates a vendor key pair. Put only the PUBLIC key in app/license_key.py before building the installer.

    python scripts/license_tool.py issue --private-key <b64> --request solicitud.txt --blocks 3 [--customer "..."]
        [--license-id CIT-2026-0001] [--sequence 2]
        Issues a perpetual license file for the machine in the request code.

    python scripts/license_tool.py show-request solicitud.txt
    python scripts/license_tool.py inspect --public-key <b64> --license-file licencia.caneitlic
"""
import argparse
import json
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.license_codec import LICENSE_PREFIX, SEATS_PER_BLOCK, generate_keypair, load_private_key, load_public_key, sign_token, verify_token  # noqa: E402
from app.licensing import REQUEST_PREFIX, decode_code  # noqa: E402


def build_license(request: dict, *, blocks: int, customer: str | None, license_id: str | None, sequence: int | None) -> dict:
    if blocks < 1:
        raise SystemExit("blocks debe ser 1 o más.")
    return {
        "license_id": license_id or request.get("license_id") or f"CIT-{datetime.now(timezone.utc):%Y}-{secrets.token_hex(3).upper()}",
        "customer": customer or request.get("company") or request.get("previous_customer") or "",
        "blocks": blocks, "seats": blocks * SEATS_PER_BLOCK, "perpetual": True,
        "installation_id": request["installation_id"], "hw": request["hw"],
        "sequence": sequence or (int(request.get("sequence") or 0) + 1),
        "issued_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "replaces_installation_id": request.get("from_installation_id"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("genkey")
    issue = sub.add_parser("issue")
    issue.add_argument("--private-key", required=True)
    issue.add_argument("--request", required=True)
    issue.add_argument("--blocks", type=int, required=True)
    issue.add_argument("--customer")
    issue.add_argument("--license-id")
    issue.add_argument("--sequence", type=int)
    issue.add_argument("--out")
    show = sub.add_parser("show-request")
    show.add_argument("request")
    inspect = sub.add_parser("inspect")
    inspect.add_argument("--public-key", required=True)
    inspect.add_argument("--license-file", required=True)
    args = parser.parse_args()

    if args.cmd == "genkey":
        private, public = generate_keypair()
        print(f"PRIVADA (guárdala fuera de cualquier servidor): {private}\nPÚBLICA (app/license_key.py): {public}")
    elif args.cmd == "issue":
        request = decode_code(REQUEST_PREFIX, Path(args.request).read_text(encoding="utf-8"))
        payload = build_license(request, blocks=args.blocks, customer=args.customer, license_id=args.license_id, sequence=args.sequence)
        text = sign_token(LICENSE_PREFIX, payload, load_private_key(args.private_key))
        out = Path(args.out or f"licencia-{payload['license_id']}-{payload['installation_id']}.caneitlic")
        out.write_text(text + "\n", encoding="utf-8")
        print(f"Licencia {payload['license_id']} ({args.blocks} bloque(s)) para {payload['installation_id']}: {out}")
    elif args.cmd == "show-request":
        print(json.dumps(decode_code(REQUEST_PREFIX, Path(args.request).read_text(encoding="utf-8")), indent=2, ensure_ascii=False))
    else:
        payload = verify_token(LICENSE_PREFIX, Path(args.license_file).read_text(encoding="utf-8"), load_public_key(args.public_key))
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
