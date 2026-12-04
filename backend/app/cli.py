import argparse
import getpass

from sqlalchemy import select

from .auth import hash_password
from .db import get_session_factory
from .models import User


def main() -> None:
    parser = argparse.ArgumentParser(description="API Reliability Monitor admin setup")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-admin", help="Create the single V1 administrator")
    create.add_argument("--email", required=True)
    sub.add_parser("reset-admin-password", help="Reset the existing administrator password")
    args = parser.parse_args()
    if args.command in {"create-admin", "reset-admin-password"}:
        password = getpass.getpass("Admin password (12+ characters): ").rstrip("\r\n")
        confirmation = getpass.getpass("Confirm password: ").rstrip("\r\n")
        if password != confirmation:
            parser.error("Passwords do not match")
        password_hash = hash_password(password)
    if args.command == "create-admin":
        email = args.email.strip().lower()
        if not email or "@" not in email:
            parser.error("Provide a valid email")
        with get_session_factory()() as db:
            if db.scalar(select(User.id).limit(1)) is not None:
                parser.error("An administrator already exists")
            db.add(User(email=email, password_hash=password_hash))
            db.commit()
        print(f"Created administrator {email}")
    elif args.command == "reset-admin-password":
        with get_session_factory()() as db:
            user = db.scalar(select(User).limit(1))
            if user is None:
                parser.error("Create an administrator first")
            user.password_hash = password_hash
            user.session_version += 1
            db.commit()
        print("Administrator password reset")


if __name__ == "__main__":
    main()
