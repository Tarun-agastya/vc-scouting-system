"""
The People list from the Mac itself — for the first admin, and for getting
back in when nobody can (processing/accounts.py). Everything else is done on
the dashboard's People page.

    python3 scripts/hubdrive_people.py list
    python3 scripts/hubdrive_people.py add you@company.de --name "Your Name" --admin
    python3 scripts/hubdrive_people.py reset you@company.de
    python3 scripts/hubdrive_people.py unlock you@company.de     # after 3 wrong passwords
    python3 scripts/hubdrive_people.py role you@company.de admin
    TOKEN=$(python3 scripts/hubdrive_people.py token you@company.de)
    curl -b "hubdrive_session=$TOKEN" http://127.0.0.1:8000/ingestion/status

token prints a sign-in that lasts one hour, for curl on this Mac.
add and reset print a one-time link: open it on this Mac (or send it to the
person) to choose a password and connect a phone. It works for
settings.invite_days days. --base-url gives the address colleagues use
(default http://127.0.0.1:8000, which only works on this Mac).
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main():
    ap = argparse.ArgumentParser(description="HubDrive's People list")
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    a = sub.add_parser("add")
    a.add_argument("email")
    a.add_argument("--name", default="")
    a.add_argument("--admin", action="store_true")
    r = sub.add_parser("reset")
    r.add_argument("email")
    u = sub.add_parser("unlock")
    u.add_argument("email")
    ro = sub.add_parser("role")
    ro.add_argument("email")
    ro.add_argument("role", choices=["admin", "member"])
    t = sub.add_parser("token")
    t.add_argument("email")
    args = ap.parse_args()

    from database.connection import SessionLocal, init_db
    from database.models import Person
    from processing import accounts

    init_db()
    db = SessionLocal()
    link = lambda token: f"{args.base_url.rstrip('/')}/dashboard/setup.html#{token}"

    def find(email):
        p = db.query(Person).filter(Person.email == accounts.normalise_email(email)).first()
        if p is None:
            sys.exit(f"{email} is not on the list. Add them with: add {email}")
        return p

    try:
        if args.cmd == "list":
            rows = accounts.list_people(db)
            if not rows:
                print("Nobody yet. Add the first admin:  add you@company.de --name \"Your Name\" --admin")
            for p in rows:
                print(f"{p['role']:7} {p['status']:13} {p['email']}  {p['name'] or ''}")
        elif args.cmd == "add":
            person, token = accounts.add_person(db, args.email, args.name, "admin" if args.admin else "member",
                                                by="HubDrive Mac (script)")
            print(f"Added {person.email} as {person.role}. One-time link "
                  f"(valid {accounts.settings.invite_days} days):\n\n  {link(token)}\n")
        elif args.cmd == "reset":
            token = accounts.reset_person(db, find(args.email))
            print(f"Sign-in reset. New one-time link:\n\n  {link(token)}\n")
        elif args.cmd == "unlock":
            person = find(args.email)
            accounts.unlock_person(db, person)
            print(f"{person.email} is unlocked; their password is unchanged.")
        elif args.cmd == "token":
            print(accounts.script_session(db, find(args.email)))
        elif args.cmd == "role":
            person = find(args.email)
            accounts.set_role(db, person, args.role)
            print(f"{person.email} is now {person.role}.")
    except accounts.AccountError as exc:
        sys.exit(str(exc))
    finally:
        db.close()


if __name__ == "__main__":
    main()
