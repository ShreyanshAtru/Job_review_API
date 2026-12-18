# Job Review API

A Django project for reviewing candidate profiles and their job application status. It brings contact details, skills, experience, a profile image, and a resume attachment into one candidate record.

The project uses Django REST Framework serializers alongside Django templates. The candidate list and detail routes currently return **HTML pages**.

## What is included

- A candidate model with contact information, skills, experience, an image, and a document attachment.
- Stored application statuses: `Apply`, `APPLIED`, `ACCEPT`, and `REJECT`.
- A page listing candidates and a detail page for an individual candidate.
- Django admin registration for creating and maintaining candidate records.
- SQLite storage and local media handling.

## Stack

Python · Django · Django REST Framework · SQLite · Django templates · django-phonenumber-field · django-cors-headers · Pillow

## Project layout

| Path | Purpose |
| --- | --- |
| `manage.py` | Django command entry point |
| `config/` | Project settings, root URL configuration, and ASGI/WSGI entry points |
| `job_api/` | Candidate app: models, serializers, views, routes, and migrations |
| `templates/` | Candidate list and detail templates |
| `static/` | CSS and JavaScript assets |
| `media/` | Uploaded profile images and documents |
| `documents/` | Sample resume files |

## Development setup notes

Compatible dependency versions have not yet been captured in a manifest. The source requires `Django`, `djangorestframework`, `django-cors-headers`, `django-phonenumber-field`, `phonenumbers`, and `Pillow`. Install compatible versions in a virtual environment before running the Django commands below.

These notes follow the checked-in project structure; installation and application startup have not been tested.

```bash
git clone https://github.com/ShreyanshAtru/Job_review_API.git
cd Job_review_API
python -m venv .venv
```

Activate the environment:

```bash
# macOS / Linux
source .venv/bin/activate
```

```powershell
# Windows PowerShell
.venv\Scripts\Activate.ps1
```

After installing the dependencies, run these commands from the repository root:

```bash
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Open `http://127.0.0.1:8000/admin/` to add candidate records. Sign in to the review workspace at `http://127.0.0.1:8000/accounts/login/`, then visit `http://127.0.0.1:8000/api/show-all-candidate/`. Create a reviewer account with `python manage.py createsuperuser` if needed.

The sign-in page includes a password reset flow at `/accounts/password_reset/`. In local development, reset emails are printed in the `runserver` console. Configure a real Django email backend before using password resets outside local development.

New reviewers can create an account themselves at `/accounts/register/` or use **Create an account** on the sign-in page. Registration signs them in automatically and grants reviewer access only, not staff or administrator privileges.

Each reviewer sees only candidates assigned to their account. Assign candidates to reviewers in Django admin using the **Assigned reviewer** field. Existing candidates are left unassigned by the migration and will not appear on a reviewer dashboard until assigned.

## Main routes

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/show-all-candidate/` | Render the candidate list |
| `GET` | `/api/candidate-info/<id>/` | Render details for an existing candidate |
| Browser | `/admin/` | Manage candidates through Django admin |

For example, after the local server is running:

```bash
curl http://127.0.0.1:8000/api/show-all-candidate/
```

This route returns an HTML page. Django project files and the `job_api` app live directly in the repository root so commands work without entering a nested project directory.

## Project status

This is a development prototype. The accept/reject route is unfinished and contains a debugging breakpoint. Stored candidate statuses can be managed through Django admin while that workflow is completed.

