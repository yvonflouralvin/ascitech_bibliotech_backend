## Les variables d'environnement qu'il faut avoir :

- LANGUAGE_CODE=fr-FR
- TIME_ZONE=UTC

## Base de données : Par default c'est SQLLite
- DB_ENGINE=django.db.backends.postgresql
- DB_NAME=postgres
- DB_USER=postgres
- DB_PASSWORD=postgres
- DB_HOST=postgres
- DB_PORT=5432

## Les cors header et les allowed origin
- ALLOWED_HOSTS=bibliotech.cd,dev.bibliotech.cd
- CSRF_TRUSTED_ORIGINS=bibliotech.cd,dev.bibliotech.cd
- CORS_ALLOWED_ORIGINS=bibliotech.cd,dev.bibliotech.cd
## Administration

L'administration courante se fait dans l'application Next.js `ascitech_bibliotech_admin`, qui
appelle l'API `/api/apps/admin/` (application `backoffice`, comptes `is_staff` ou
superutilisateur uniquement) :

| Endpoint | Rôle |
| --- | --- |
| `me/`, `stats/` | compte connecté, tableau de bord |
| `books/` | livres (multipart : `book_file`, `cover_image`, `remove_cover_image`) ; `retry/`, `cover/`, `bulk/` |
| `classes/`, `categories/` | référentiels |
| `students/`, `students/import/` | élèves et leur compte ; import CSV (`dry_run`) |
| `users/` | comptes ; seul un superutilisateur gère les administrateurs |

L'administration Django (`/admin/`) reste disponible **en secours, pour les superutilisateurs**.
