"""Credential policy (0.7.1): no predictable user names and no common or leaked passwords.

Everything is local (no internet needed):

* User names: the ones attackers try first (admin, administrator, root, sa,
  test, guest, soporte…) and their variants (Admin1, adm1n, superadmin,
  admin_empresa, r00t…) are refused.
* Passwords: refused when they are in the list of the 30,000 most common
  leaked passwords (zxcvbn, MIT), when they are just a common word with digits
  or symbols around it («Password2026!», «P@ssw0rd», «Mexico123#»), when they
  contain the user name or the person's name, the product names, a keyboard
  pattern or the same character four times in a row.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).parent / "data" / "common_passwords.txt"

# Names attackers try first. Compared after normalising (lower case, no accents, «leet» undone).
RESERVED_USERNAMES = {
    "admin", "administrator", "administrador", "administracion", "adm", "admin1", "root", "sa", "sys", "sysadmin",
    "system", "sistema", "sistemas", "superuser", "superusuario", "super", "user", "usuario", "users", "test",
    "tester", "testing", "prueba", "pruebas", "guest", "invitado", "demo", "operator", "operador", "support",
    "soporte", "manager", "master", "owner", "webmaster", "postmaster", "hostmaster", "info", "default", "backup",
    "ftp", "oracle", "postgres", "mysql", "dbadmin", "server", "servidor", "biostar", "suprema", "cane", "caneit",
    "attendance", "asistencia", "public", "publico", "anonymous", "anonimo", "nobody", "service", "servicio",
    "helpdesk", "it", "ti", "tecnico", "técnico", "access", "acceso", "control", "login", "temp", "temporal",
}
# A user name that contains one of these anywhere is a variant (superadmin, admin_cane, jadmin, sysroot…).
RESERVED_FRAGMENTS = ("admin", "administr", "root", "superuser", "superusuario")
# A user name that starts or ends with one of these is a variant (test1, guest_2, usuario01, soporte-ti…).
RESERVED_EDGES = ("test", "guest", "demo", "user", "usuario", "invitado", "prueba", "soporte", "support",
                  "sistema", "system", "operador", "operator", "default", "sysadm")

# Spanish / Mexican words that are common in passwords but missing from the English-centric list.
EXTRA_WORDS = {
    "contrasena", "clave", "secreto", "hola", "holamundo", "tequiero", "teamo", "amor", "amorcito", "mexico",
    "chihuahua", "monterrey", "guadalajara", "jalisco", "america", "chivas", "pumas", "cruzazul", "tigres",
    "rayados", "barcelona", "madrid", "futbol", "familia", "princesa", "corazon", "mariposa", "estrella",
    "bienvenido", "bienvenida", "empresa", "oficina", "trabajo", "nomina", "recursos", "asistencia", "checador",
    "entrada", "salida", "usuario", "admin", "administrador", "sistema", "seguridad", "acceso", "control",
    "cambiar", "cambiame", "nueva", "nuevo", "inicio", "primavera", "verano", "otono", "invierno", "enero",
    "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre",
    "diciembre", "lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo", "guadalupe",
    "jesus", "cristo", "dios", "angel", "gato", "perro", "tigre", "leon", "aguila", "sol", "luna",
    "cane", "caneit", "biostar", "suprema", "attendance", "hub", "qwerty", "asdfgh", "zxcvbn", "abcdef",
    "welcome", "letmein", "password", "passw", "pass", "secret", "changeme", "default", "temporal",
}
PRODUCT_WORDS = ("caneit", "cane-it", "biostar", "suprema", "attendance")
KEYBOARD_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm", "1234567890", "0987654321", "abcdefghijklmnopqrstuvwxyz",
                 "1qaz2wsx3edc", "qazwsxedc", "poiuytrewq")
LEET = str.maketrans({"0": "o", "1": "i", "!": "i", "|": "i", "3": "e", "4": "a", "@": "a", "5": "s", "$": "s",
                      "7": "t", "+": "t", "8": "b", "9": "g"})


@lru_cache(maxsize=1)
def common_passwords() -> frozenset[str]:
    try:
        words = {line.strip().lower() for line in DATA.read_text(encoding="utf-8").splitlines()
                 if line.strip() and not line.startswith("#")}
    except OSError:
        words = set()
    return frozenset(words | EXTRA_WORDS)


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return text.lower()


def _letters(text: str) -> str:
    return re.sub(r"[^a-z]", "", _plain(text).translate(LEET))


# ------------------------------------------------------------------ user names
def username_problems(username: str) -> list[str]:
    raw = (username or "").strip()
    if not raw:
        return ["Escribe un nombre de usuario."]
    plain = _plain(raw)
    letters = _letters(raw)
    candidates = {plain, re.sub(r"[^a-z0-9]", "", plain), letters, re.sub(r"\d+$", "", plain)}
    reserved = (any(c in RESERVED_USERNAMES for c in candidates)
                or any(f in letters for f in RESERVED_FRAGMENTS)
                or any(letters.startswith(e) or letters.endswith(e) for e in RESERVED_EDGES))
    problems = []
    if reserved:
        problems.append(f"El usuario «{raw}» es de los más usados en ataques (como admin, administrador, root o test, "
                        "y sus variantes). Usa uno personal, por ejemplo la inicial y el apellido: jperez.")
    elif len(letters) < 3:
        problems.append("El usuario debe incluir al menos 3 letras.")
    return problems


def ensure_username(username: str) -> None:
    from fastapi import HTTPException
    problems = username_problems(username)
    if problems:
        raise HTTPException(422, " ".join(problems))


# ------------------------------------------------------------------ passwords
def _is_keyboard_or_repeated(core: str) -> bool:
    if re.search(r"(.)\1{3,}", core):
        return True
    for row in KEYBOARD_ROWS:
        for size in range(5, len(row) + 1):
            for start in range(0, len(row) - size + 1):
                if row[start:start + size] in core:
                    return True
    return False


def password_problems(password: str, username: str | None = None, full_name: str | None = None) -> list[str]:
    """Problems beyond the length/character rules. Empty list = acceptable."""
    if not password:
        return []
    words = common_passwords()
    plain = _plain(password)
    deleet = plain.translate(LEET)
    stripped = re.sub(r"^[^a-z]+|[^a-z]+$", "", plain)          # «Password2026!» -> «password»
    stripped_deleet = re.sub(r"^[^a-z]+|[^a-z]+$", "", deleet)  # «P@ssw0rd!» -> «password»
    letters_only = re.sub(r"[^a-z]", "", deleet)
    problems: list[str] = []
    if plain in words or deleet in words or re.sub(r"[^a-z0-9]", "", plain) in words:
        problems.append("Esa contraseña aparece en las listas de contraseñas filtradas más usadas.")
    elif any(len(c) >= 3 and c in words for c in {stripped, stripped_deleet, letters_only}):
        word = next(c for c in (stripped_deleet, stripped, letters_only) if len(c) >= 3 and c in words)
        problems.append(f"Esa contraseña es una palabra muy común («{word}») con números o símbolos; los ataques la prueban primero.")
    if username:
        user = _letters(username)
        if len(user) >= 3 and user in letters_only:
            problems.append("La contraseña no debe contener el nombre de usuario.")
    if full_name:
        for part in re.split(r"\s+", _plain(full_name)):
            part = re.sub(r"[^a-z]", "", part)
            if len(part) >= 4 and part in letters_only:
                problems.append("La contraseña no debe contener tu nombre o apellido.")
                break
    if any(p.replace("-", "") in letters_only for p in PRODUCT_WORDS):
        problems.append("La contraseña no debe contener el nombre del sistema (CANE-IT, BioStar, Suprema).")
    if _is_keyboard_or_repeated(deleet) or _is_keyboard_or_repeated(plain):
        problems.append("Evita secuencias del teclado (qwerty, 12345) o el mismo carácter repetido.")
    return problems
