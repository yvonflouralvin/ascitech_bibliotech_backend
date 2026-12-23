"""Import d'eleves depuis un fichier CSV (export tableur).

Le fichier est lu en entier, chaque ligne est verifiee, puis tout est cree dans
une seule transaction : un import n'est jamais partiel. En simulation
(`dry_run`), on renvoie le meme rapport sans rien ecrire.

Colonnes reconnues (entete obligatoire, casse et accents ignores) :

- `nom` (ou `nom complet`, `full_name`) — obligatoire ;
- `email` — obligatoire, sert d'identifiant de connexion ;
- `classe` (ou `class`) — facultatif, doit correspondre a une classe existante ;
- `identifiant` (ou `username`, `nom d'utilisateur`) — facultatif, deduit de l'email ;
- `mot de passe` (ou `password`) — facultatif, genere s'il est absent.
"""

import csv
import io
import re
import secrets
import unicodedata

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction

from school.models import Class, Student

from .serializers import MIN_PASSWORD_LENGTH

User = get_user_model()

MAX_ROWS = 2000
MAX_BYTES = 2 * 1024 * 1024

COLUMN_ALIASES = {
    'full_name': ('nom', 'nom complet', 'nom et prenom', 'nom et prenoms', 'full_name', 'fullname', 'eleve'),
    'email': ('email', 'e-mail', 'mail', 'courriel', 'adresse email'),
    'school_class': ('classe', 'class', 'school_class'),
    'username': ('identifiant', 'username', "nom d'utilisateur", 'nom utilisateur', 'login'),
    'password': ('mot de passe', 'password', 'mdp'),
}

# Sans caracteres ambigus (0/O, 1/l/I) : le mot de passe est souvent recopie
# a la main depuis une feuille imprimee.
PASSWORD_ALPHABET = 'abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789'
GENERATED_PASSWORD_LENGTH = 10


class StudentImportError(Exception):
    """Fichier illisible dans son ensemble (encodage, entete, taille)."""


def _normalize(text: str) -> str:
    text = unicodedata.normalize('NFKD', text or '')
    text = ''.join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r'\s+', ' ', text.replace('_', ' ').strip().lower())


_ALIAS_LOOKUP = {
    _normalize(alias): key for key, aliases in COLUMN_ALIASES.items() for alias in aliases
}


def generate_password() -> str:
    return ''.join(secrets.choice(PASSWORD_ALPHABET) for _ in range(GENERATED_PASSWORD_LENGTH))


def _decode(raw: bytes) -> str:
    # Excel enregistre souvent en Windows-1252 ; utf-8-sig retire le BOM.
    for encoding in ('utf-8-sig', 'cp1252'):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise StudentImportError("Encodage du fichier non reconnu. Enregistrez-le en CSV UTF-8.")


def _read_rows(text: str):
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=';,\t')
    except csv.Error:
        # Excel en francais exporte avec des points-virgules.
        delimiter = ';' if sample.count(';') >= sample.count(',') else ','
        return list(csv.reader(io.StringIO(text), delimiter=delimiter))
    reader = csv.reader(io.StringIO(text), dialect)
    return [row for row in reader]


def _username_base(email: str) -> str:
    local = _normalize(email.split('@')[0])
    return re.sub(r'[^a-z0-9._-]', '', local.replace(' ', '.')) or 'eleve'


def parse(raw: bytes, organization):
    """Lit le fichier et renvoie les lignes verifiees, sans rien ecrire."""
    if len(raw) > MAX_BYTES:
        raise StudentImportError("Le fichier dépasse 2 Mo.")

    rows = [r for r in _read_rows(_decode(raw)) if any(cell.strip() for cell in r)]
    if not rows:
        raise StudentImportError("Le fichier est vide.")

    header = [_ALIAS_LOOKUP.get(_normalize(cell)) for cell in rows[0]]
    missing = [label for key, label in (('full_name', 'nom'), ('email', 'email')) if key not in header]
    if missing:
        raise StudentImportError(
            "Colonnes obligatoires absentes de la première ligne : " + ', '.join(missing) + '.'
        )

    body = rows[1:]
    if not body:
        raise StudentImportError("Le fichier ne contient aucun élève.")
    if len(body) > MAX_ROWS:
        raise StudentImportError(f"{len(body)} lignes : l'import est limité à {MAX_ROWS} élèves par fichier.")

    # Classes et comptes de l'organisation seulement : un meme email peut
    # exister dans un autre etablissement.
    classes = {_normalize(c.name): c for c in Class.objects.filter(organization=organization)}
    members = User.objects.filter(organization=organization)
    existing_emails = {e.lower() for e in members.values_list('email', flat=True)}
    existing_usernames = {u.lower() for u in members.values_list('username', flat=True)}
    seen_emails, seen_usernames = set(), set()

    results = []
    for offset, cells in enumerate(body):
        line = offset + 2  # numero de ligne affiche par le tableur
        values = {}
        for index, key in enumerate(header):
            if key and index < len(cells) and key not in values:
                values[key] = cells[index].strip()

        errors = []
        full_name = values.get('full_name', '')
        email = values.get('email', '')
        username = values.get('username', '')
        password = values.get('password', '')
        class_label = values.get('school_class', '')

        if not full_name:
            errors.append("Nom manquant.")

        if not email:
            errors.append("Email manquant.")
        else:
            try:
                validate_email(email)
            except ValidationError:
                errors.append(f"Email invalide : {email}.")
            else:
                key = email.lower()
                if key in existing_emails:
                    errors.append("Cet email est déjà utilisé par un compte existant.")
                elif key in seen_emails:
                    errors.append("Cet email apparaît plusieurs fois dans le fichier.")
                seen_emails.add(key)

        school_class = None
        if class_label:
            school_class = classes.get(_normalize(class_label))
            if school_class is None:
                errors.append(f"Classe inconnue : {class_label}.")

        if username:
            key = username.lower()
            if key in existing_usernames:
                errors.append("Ce nom d'utilisateur est déjà pris.")
            elif key in seen_usernames:
                errors.append("Ce nom d'utilisateur apparaît plusieurs fois dans le fichier.")
        elif email:
            base = _username_base(email)
            username, counter = base, 1
            while username.lower() in existing_usernames or username.lower() in seen_usernames:
                counter += 1
                username = f"{base}{counter}"
        seen_usernames.add(username.lower())

        generated = False
        if password and len(password) < MIN_PASSWORD_LENGTH:
            errors.append(f"Mot de passe trop court ({MIN_PASSWORD_LENGTH} caractères minimum).")
        if not password:
            password = generate_password()
            generated = True

        results.append({
            'line': line,
            'full_name': full_name,
            'email': email,
            'username': username,
            'school_class': school_class.id if school_class else None,
            'school_class_name': school_class.name if school_class else (class_label or None),
            'password': password,
            'password_generated': generated,
            'errors': errors,
        })
    return results


@transaction.atomic
def create_students(rows, organization):
    for row in rows:
        user = User.objects.create_user(
            organization=organization,
            username=row['username'],
            email=row['email'],
            password=row['password'],
            full_name=row['full_name'],
        )
        Student.objects.create(
            user=user,
            full_name=row['full_name'],
            school_class_id=row['school_class'],
        )
