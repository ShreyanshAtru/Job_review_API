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
| `aviate_job/job_portal/manage.py` | Django command entry point |
| `aviate_job/job_portal/job_api/` | Candidate model, serializers, views, and routes |
| `aviate_job/job_portal/job_portal/` | Project settings and root URL configuration |
| `aviate_job/job_portal/template/` | Candidate list and detail templates |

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

After installing the dependencies, initialize the database from the directory containing `manage.py`:

```bash
cd aviate_job/job_portal
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Open `http://127.0.0.1:8000/admin/` to add candidate records, then visit `http://127.0.0.1:8000/api/show-all-candidate/`.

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

This route returns an HTML page.

## Project status

This is a development prototype. The accept/reject route is unfinished and contains a debugging breakpoint. Stored candidate statuses can be managed through Django admin while that workflow is completed.

