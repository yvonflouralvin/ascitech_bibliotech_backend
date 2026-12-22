"""Acces au contenu des livres stocke sur le systeme de fichiers.

Chaque livre possede un dossier `<BOOKS_CONTENT_ROOT>/<book_uuid>/` contenant une
page par fichier, sous la forme `content_01.txt`, `content_02.txt`, ...  Le fichier
contient l'image de la page encodee en base64.

Ce module centralise la resolution des chemins pour deux raisons :

1. la lecture d'une page ne doit jamais dependre du repertoire courant du process ;
2. la convention de nommage n'est pas garantie identique pour tous les imports
   (largeur du zero-padding, extension, index de depart).  Les livres importes
   depuis un EPUB, par exemple, n'ont pas forcement de `content_01.txt` : la
   resolution est donc tolerante et sait retrouver la premiere page disponible.
"""

from __future__ import annotations

import re
from pathlib import Path
from uuid import UUID

from django.conf import settings

# Extensions acceptees pour une page. `.txt`/`.b64` contiennent du base64 ;
# les extensions image sont lues en binaire puis encodees a la volee.
TEXT_SUFFIXES = {".txt", ".b64"}
BINARY_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
PAGE_SUFFIXES = TEXT_SUFFIXES | BINARY_SUFFIXES

# `content_01.txt`, `content_1.txt`, `content_001.jpg`, `page_01.txt`, `01.txt`...
PAGE_FILE_RE = re.compile(
    r"^(?:content|page|p)?[-_]?(\d+)(?P<ext>\.[A-Za-z0-9]+)$",
    re.IGNORECASE,
)

# Signatures base64 des formats d'image usuels, pour renseigner le type MIME
# plutot que de supposer du JPEG cote client.
BASE64_MAGIC = (
    ("/9j/", "image/jpeg"),
    ("iVBORw0KGgo", "image/png"),
    ("R0lGOD", "image/gif"),
    ("UklGR", "image/webp"),
    ("PHN2Zw", "image/svg+xml"),
    ("PD94bWw", "image/svg+xml"),
)
DEFAULT_MIME = "image/jpeg"


def guess_mime(payload: str) -> str:
    """Deduit le type MIME d'une image a partir de son prefixe base64."""
    head = payload.lstrip()[:16]
    for prefix, mime in BASE64_MAGIC:
        if head.startswith(prefix):
            return mime
    return DEFAULT_MIME


def book_directory(book_id) -> Path | None:
    """Dossier de contenu d'un livre, ou None si l'identifiant n'est pas un UUID.

    Le passage par `UUID()` garantit qu'aucune valeur controlee par le client ne
    peut sortir de `BOOKS_CONTENT_ROOT` (pas de `..`, pas de separateur).
    """
    try:
        book_uuid = UUID(str(book_id))
    except (ValueError, AttributeError, TypeError):
        return None
    return Path(settings.BOOKS_CONTENT_ROOT) / str(book_uuid)


def _page_index(path: Path) -> int | None:
    match = PAGE_FILE_RE.match(path.name)
    if not match or path.suffix.lower() not in PAGE_SUFFIXES:
        return None
    return int(match.group(1))


def page_files(book_id) -> dict[int, Path]:
    """Table {numero de page -> fichier} pour un livre.

    Tolere les differentes largeurs de zero-padding et extensions.  En cas de
    doublon (`content_1.txt` et `content_01.txt`), le nom le plus court gagne
    pour rester deterministe.
    """
    directory = book_directory(book_id)
    if directory is None or not directory.is_dir():
        return {}

    found: dict[int, Path] = {}
    for entry in directory.iterdir():
        if not entry.is_file():
            continue
        index = _page_index(entry)
        if index is None:
            continue
        current = found.get(index)
        if current is None or (len(entry.name), entry.name) < (len(current.name), current.name):
            found[index] = entry
    return found


def resolve_page(book_id, order: int) -> Path | None:
    """Fichier correspondant a la page `order`, ou None s'il n'existe pas."""
    directory = book_directory(book_id)
    if directory is None:
        return None

    # Chemin direct (cas nominal, sans lister le dossier) : `content_01.txt`.
    for name in (f"content_{order:02}.txt", f"content_{order}.txt"):
        candidate = directory / name
        if candidate.is_file():
            return candidate

    return page_files(book_id).get(order)


#: Valeur de `Book.cover_page` signifiant « aucune page exploitable ».
GENERATED_COVER = 0


def resolve_cover(book_id, cover_page: int = 1) -> Path | None:
    """Fichier a utiliser comme couverture, selon le reglage du livre.

    `cover_page` provient du champ `Book.cover_page`, modifiable dans
    l'administration :

    - `0` : aucune page ne convient. On renvoie None et le client dessine une
      couverture generee. C'est la valeur par defaut des EPUB, dont la
      conversion en images commence par des pages blanches.
    - `n` : la page `n` du livre, avec repli sur la premiere page disponible si
      elle n'existe pas (numerotation inhabituelle, page manquante).
    """
    if cover_page is None or cover_page <= GENERATED_COVER:
        return None

    direct = resolve_page(book_id, cover_page)
    if direct is not None:
        return direct

    # Le reglage pointe une page absente : plutot que de ne rien afficher, on
    # retombe sur la premiere page presente.
    pages = page_files(book_id)
    if not pages:
        return None
    return pages[min(pages)]


def cover_image_path(book) -> Path | None:
    """Page de garde envoyee depuis l'administration, si le fichier existe.

    Le nom est fixe par le modele (`<uuid>.<ext>`), mais on verifie qu'il reste
    dans `BOOKS_COVER_ROOT` : une valeur alteree en base ne doit pas permettre
    de lire un autre fichier du serveur.
    """
    if not book.cover_image:
        return None
    root = Path(settings.BOOKS_COVER_ROOT).resolve()
    try:
        path = (root / book.cover_image.name).resolve()
    except (OSError, ValueError):
        return None
    if path.parent != root or path.suffix.lower() not in BINARY_SUFFIXES:
        return None
    return path if path.is_file() else None


def read_page_payload(path: Path) -> str:
    """Contenu base64 d'un fichier de page, quelle que soit son extension."""
    if path.suffix.lower() in BINARY_SUFFIXES:
        import base64

        return base64.b64encode(path.read_bytes()).decode("ascii")
    return path.read_text(encoding="utf-8")


def count_pages(book_id) -> int:
    """Nombre de pages reellement disponibles sur le disque pour un livre."""
    return len(page_files(book_id))


# --- Vignettes -------------------------------------------------------------
#
# Une page pleine resolution pese environ 1 Mo en base64. Afficher une grille de
# 70 couvertures a cette taille est inutilement couteux, en particulier sur une
# connexion mobile : on genere donc une version reduite, mise en cache sur disque.

THUMBNAIL_QUALITY = 78
MIN_THUMBNAIL_WIDTH = 80
MAX_THUMBNAIL_WIDTH = 1200


def _thumbnail_root() -> Path:
    return Path(
        getattr(
            settings,
            "BOOKS_THUMBNAIL_ROOT",
            Path(settings.BOOKS_CONTENT_ROOT).parent / ".thumbnails",
        )
    )


def _decode_source(path: Path) -> bytes:
    """Octets bruts de l'image, que le fichier soit du base64 ou du binaire."""
    import base64

    if path.suffix.lower() in BINARY_SUFFIXES:
        return path.read_bytes()
    return base64.b64decode(path.read_text(encoding="utf-8"), validate=False)


def build_thumbnail(path: Path, width: int) -> tuple[str, str] | None:
    """Vignette JPEG encodee en base64, ou None si la reduction est impossible.

    Retourner None n'est pas une erreur : l'appelant sert alors l'image
    d'origine. C'est le cas si Pillow n'est pas installe ou si le fichier
    source n'est pas une image exploitable.
    """
    import base64

    width = max(MIN_THUMBNAIL_WIDTH, min(int(width), MAX_THUMBNAIL_WIDTH))

    try:
        from PIL import Image
    except ImportError:
        return None

    cache_dir = _thumbnail_root()
    try:
        stamp = int(path.stat().st_mtime)
    except OSError:
        return None

    cache_file = cache_dir / f"{path.parent.name}_{path.stem}_{width}_{stamp}.jpg"

    if cache_file.is_file():
        try:
            return base64.b64encode(cache_file.read_bytes()).decode("ascii"), "image/jpeg"
        except OSError:
            pass

    try:
        import io

        with Image.open(io.BytesIO(_decode_source(path))) as image:
            image = image.convert("RGB")
            # La hauteur est laissee libre : `thumbnail` conserve le ratio.
            image.thumbnail((width, width * 4), Image.LANCZOS)

            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=THUMBNAIL_QUALITY, optimize=True)
            payload = buffer.getvalue()
    except Exception:
        # Image illisible, tronquee ou format non supporte : on laisse
        # l'appelant servir l'original.
        return None

    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file.write_bytes(payload)
    except OSError:
        # Cache non inscriptible (volume en lecture seule) : sans consequence,
        # la vignette est simplement regeneree a chaque appel.
        pass

    return base64.b64encode(payload).decode("ascii"), "image/jpeg"
