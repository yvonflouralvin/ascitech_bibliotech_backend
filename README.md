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
## Organisations

Chaque établissement est une **organisation** (`organizations.Organization`) : livres,
classes, domaines et comptes lui appartiennent, et rien n'est visible d'une organisation à
l'autre. La migration `organizations/0001` crée « Ascitech » (code `ascitech`) et y rattache
toutes les données existantes.

Connexion `POST /api/apps/auth/` : `{"email", "password", "organization"?}`. Le code est
facultatif ; il n'est exigé (`400 {"code": "organization_required"}`) que si le même email et
le même mot de passe existent dans plusieurs organisations. Une organisation désactivée ne
peut plus se connecter et ses jetons sont refusés.

`manage.py classify_books --organization <code>` classe les livres d'une organisation.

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
| `organizations/` | organisations (superutilisateurs) : création avec domaines de départ et premier administrateur |
| `activity/live/`, `activity/summary/`, `activity/overview/?days=` | statistiques de lecture (élèves seulement) |
| `students/<id>/activity/`, `books/<id>/activity/` | temps passé par élève et par livre |

### Mesure de l'activité

Les applications élèves envoient leurs sessions à `POST /api/apps/activity/` :

```json
{"sessions": [{"id": "<uuid client>", "kind": "app|reading", "book": "<uuid|null>",
  "started_at": "…", "ended_at": "…", "active_seconds": 540, "pages_viewed": 6,
  "last_page": 12, "progress": 0.12, "platform": "android|ios|web|other",
  "client": "flutter", "live": true}]}
```

Envoi toutes les 30 s pendant l'utilisation (`live: true`), et en différé après une période
hors connexion. L'envoi est idempotent : le serveur garde le maximum de chaque compteur. Le
temps actif est borné par la durée de la session, les dates à 60 jours en arrière, et un
livre inaccessible à l'élève est refusé. Les jours et créneaux sont calculés dans
`STATS_TIME_ZONE` (défaut `Africa/Kinshasa`).

Conservation : 24 mois (politique de confidentialité). Planifier
`python manage.py purge_activity` (par exemple chaque nuit).

Un administrateur ne voit que son organisation. Un superutilisateur choisit l'organisation
affichée avec l'en-tête `X-Organization: <id>` (la sienne par défaut).

L'administration Django (`/admin/`) reste disponible **en secours, pour les superutilisateurs**.
