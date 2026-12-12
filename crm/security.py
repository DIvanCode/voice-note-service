import hashlib
import secrets
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError
from fastapi import HTTPException, Request
from crm.database import connect

hasher = PasswordHasher()
_dummy = hasher.hash(secrets.token_urlsafe(32))
COOKIE = "crm_session"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(password):
    if not isinstance(password, str) or not 12 <= len(password) <= 256:
        raise HTTPException(422, "Пароль должен содержать от 12 до 256 символов")
    return hasher.hash(password)


def verify(encoded, password):
    if not isinstance(password, str) or len(password) > 256:
        return False
    try:
        return hasher.verify(encoded or _dummy, password) and encoded is not None
    except (VerificationError, InvalidHashError):
        return False


def login(login_name, password, ip):
    # Commit the attempt even when authentication fails.
    with connect() as db:
        db.execute("DELETE FROM login_attempts WHERE expires_at < now()")
        bucket = digest(ip + ":" + login_name.casefold()[:100])
        def increment(key):
            return db.execute("""
                INSERT INTO login_attempts(bucket, attempts, expires_at)
                VALUES (%s, 1, now() + interval '15 minutes')
                ON CONFLICT(bucket) DO UPDATE SET attempts = login_attempts.attempts + 1
                RETURNING attempts
            """, (key,)).fetchone()["attempts"]
        ip_attempts = increment(digest("ip:" + ip))
        attempt = increment(bucket)
        user = db.execute("SELECT * FROM users WHERE login=%s AND active", (login_name,)).fetchone()
    if attempt > 8 or ip_attempts > 100:
        raise HTTPException(429, "Слишком много попыток. Попробуйте позже.")
    if not verify(user["password_hash"] if user else None, password):
        raise HTTPException(401, "Неверный логин или пароль")
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    with connect() as db:
        # Recheck credentials/status in case admin reset during verification.
        current = db.execute("SELECT active,password_hash FROM users WHERE id=%s FOR UPDATE", (user["id"],)).fetchone()
        if not current or not current["active"] or current["password_hash"] != user["password_hash"]:
            raise HTTPException(401, "Неверный логин или пароль")
        db.execute("DELETE FROM sessions WHERE expires_at < now()")
        db.execute("INSERT INTO sessions VALUES (%s,%s,%s,now()+interval '12 hours')",
                   (digest(token), user["id"], csrf))
        db.execute("DELETE FROM login_attempts WHERE bucket=%s", (bucket,))
    return token, csrf


def identity(request: Request):
    token = request.cookies.get(COOKIE, "")
    if not token or len(token) > 128:
        raise HTTPException(401, "Требуется вход")
    with connect() as db:
        user = db.execute("""
            SELECT u.id,u.login,u.role,s.csrf,a.id AS agent_id
            FROM sessions s JOIN users u ON u.id=s.user_id
            LEFT JOIN agents a ON a.user_id=u.id
            WHERE s.token_hash=%s AND s.expires_at>now() AND u.active
        """, (digest(token),)).fetchone()
    if not user:
        raise HTTPException(401, "Требуется вход")
    return user


def csrf_check(user, token):
    if not isinstance(token, str) or not secrets.compare_digest(user["csrf"].encode(), token.encode()):
        raise HTTPException(403, "Недействительный CSRF-токен")


def admin(user):
    if user["role"] != "admin":
        raise HTTPException(403, "Недостаточно прав")
