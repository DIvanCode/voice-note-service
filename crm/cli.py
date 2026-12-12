"""Create the first (or an additional) administrator interactively."""
import getpass
import argparse
from crm.database import connect, migrate
from crm.security import password_hash


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["create-admin"])
    parser.add_argument("--login", required=True)
    args = parser.parse_args()
    login = args.login.strip()
    if not 1 <= len(login) <= 100:
        parser.error("Invalid login")
    password = getpass.getpass("Password (min 12 characters): ")
    if password != getpass.getpass("Repeat password: "):
        parser.error("Passwords do not match")
    migrate()
    with connect() as db:
        db.execute("INSERT INTO users(login,password_hash,role) VALUES (%s,%s,'admin')",
                   (login, password_hash(password)))
    print("Administrator created")


if __name__ == "__main__":
    main()
