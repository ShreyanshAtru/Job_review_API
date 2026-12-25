# Job Tailoring Workspace Product Plan

## Product goal

Give a job seeker a focused workspace to compare one of their resumes with a specific job description, understand the evidence behind the comparison, choose useful edits, and download a tailored copy.

This is a separate experience from the current profile and resume-library dashboard. The dashboard remains the place to manage profile details and source resumes. The tailoring workspace is the place to work on one application at a time.

## Product principles

- **Ground every claim.** Match findings and suggested edits point to text in the source resume or job description.
- **Let the user decide.** The product proposes changes; users can accept, edit, or skip them before creating a tailored version.
- **Be clear about uncertainty.** “Not found in this resume” does not mean “the applicant lacks this skill.”
- **Keep versions safe.** Never overwrite the uploaded source resume. Every tailored document is a separate, named version.
- **Make AI visible through useful interaction.** Show what the system is extracting, comparing, and drafting. Use progressive results, evidence cards, and clear explanations instead of a generic form with an “AI score.”

## Main user journey

1. From the dashboard, the user chooses **Tailor for a job** or chooses **Tailor** on a completed resume.
2. A dedicated workspace opens. The user selects a parsed resume if one was not preselected.
3. The user provides the job description by pasting text or entering a URL.
4. For a URL, the system extracts content from that submitted page only. The user reviews and can edit the extracted job description before analysis.
5. The system compares the job requirements with the selected resume and shows evidence, partial matches, and items not found in the resume.
6. The user reviews suggestions one by one, edits or skips them, and asks the system to create a tailored draft.
7. The user previews the draft, saves it as a version for that job, and downloads it.

## Experience and page structure

### Entry points

- Replace the dashboard’s “Coming soon” panel with a clear **Tailor a resume to a job** action.
- Add a **Tailor** action beside each resume that has completed parsing.
- Keep the existing upload and parse-status flow. Disable tailoring for resumes that are still parsing and explain why.

### Dedicated workspace

Use a separate route family, such as `/tailor/`, `/tailor/new/`, and `/tailor/<analysis_id>/`. Keep the account navigation, but give this page its own focused layout and visual identity.

The page should feel like an AI workbench while remaining calm and readable:

- A clear progress rail: **Resume → Job description → Match → Suggestions → Preview**.
- A refined indigo/violet visual system with a restrained gradient or ambient accent around the AI work area.
- Distinct cards for requirements, resume evidence, gaps, and proposed edits.
- An activity state that explains the current work, such as “Reading the job description,” “Finding evidence in your resume,” or “Drafting selected changes.”
- Progressive disclosure: show the useful summary first, then let users open evidence and rationale.
- Responsive layout that keeps the current step and primary action obvious on narrow screens.
- Accessible status announcements, keyboard operation, contrast, and reduced-motion support.

Avoid decorative chat as the main interface. This task is structured: a guided workspace with evidence and controlled edits is easier to trust than an empty chat box.

## Feature breakdown

### Feature 1 — Start a tailoring session

**User value:** Start from an existing resume without re-uploading it.

- Select one of the user’s parsed resumes.
- Show filename, upload date, parsing state, and a short profile summary so the user can choose the right version.
- Preserve a resume profile/version ID as the source for this analysis.
- If the user has no parsed resume, route them back to upload or show the parsing state.

**Acceptance criteria:** A session can only use a resume owned by the signed-in user and ready for analysis. The source resume cannot be modified by the session.

### Feature 2 — Job description input: paste or URL

**User value:** Provide the job requirements in the way that is easiest for them.

- Offer two clear input modes: **Paste job description** and **Use a job URL**.
- For pasted text, validate that enough readable content was supplied and allow the user to optionally enter company and role names.
- For a URL, fetch only the exact submitted page. Do not crawl linked pages or the rest of the site.
- Use a replaceable extraction adapter so the product can use Crawl4AI or another scraper without coupling the domain model to one provider.
- Show the page title, submitted URL, and extracted text. Let the user edit or replace the text before proceeding.
- If the page is blocked, empty, or poorly extracted, explain the issue and offer paste as a fallback.
- Save the reviewed job text snapshot with the session so results can be reproduced even if the source page changes.

**Acceptance criteria:** Analysis never runs on silently truncated or failed extraction. The user can see and correct the exact job text being analyzed.

### Feature 3 — Job requirements analysis

**User value:** Turn an unstructured description into a readable checklist.

- Extract role title, responsibilities, required qualifications, preferred qualifications, skills, experience expectations, and location when present.
- Preserve the source text span for each extracted requirement.
- Allow the user to correct the extracted title or requirement list before comparison.
- Label ambiguous or inferred requirements as uncertain instead of presenting them as facts.

**Acceptance criteria:** Every displayed requirement links back to source text or is clearly marked as an inference for user review.

### Feature 4 — Resume-to-job comparison

**User value:** Understand where the resume supports the role and where it may need attention.

- Group requirements into **Evidence found**, **Some evidence**, and **Not found in this resume**.
- Show concise resume evidence for each finding, including resume section and page when available.
- Explain why a requirement is partial or unsupported.
- Distinguish required from preferred qualifications.
- Provide an overall summary such as “Strong evidence for backend experience; cloud deployment experience is not clearly described.”
- Avoid an opaque pass/fail decision or a score presented as a hiring outcome.

**Acceptance criteria:** Every positive match has supporting resume evidence. A missing phrase is not described as proof that the user lacks the underlying skill.

### Feature 5 — AI suggestions and review

**User value:** Improve relevance while keeping the user in control of what is said.

- Suggest edits to the summary, skills ordering, and experience bullets where supported by source evidence.
- For every suggestion, show the current text, proposed text, rationale, and source evidence.
- Let the user accept, edit, or skip each suggestion.
- Flag suggestions that need confirmation from the user. Do not invent employers, dates, skills, metrics, credentials, or responsibilities.
- Show the impact of selected suggestions on the requirement checklist without promising interview or ATS outcomes.

**Acceptance criteria:** No draft is saved until the user reviews the selected changes. Unsupported facts are blocked or explicitly requested as user-provided additions.

### Feature 6 — Tailored resume editor and preview

**User value:** Review the complete result before downloading it.

- Present a clean, structured resume preview with changed sections highlighted.
- Allow edits to generated content and basic section ordering.
- Show a change summary and preserve the source resume reference.
- Let the user name the version, for example “Backend Engineer — Acme”.
- Save the job text snapshot, source resume version, accepted suggestions, final content, and generation metadata.

**Acceptance criteria:** The user can distinguish original content from changed content and can return to a saved tailored version later.

### Feature 7 — Export and version management

**User value:** Use the tailored resume outside the product and keep track of application-specific copies.

- Generate a consistently formatted downloadable document. Start with DOCX; add PDF once rendering quality is dependable.
- Keep the original uploaded document available and unchanged.
- List tailored versions under the relevant job/session with date and source resume name.
- Allow download and deletion of tailored versions.
- Validate final document content against the user-approved draft before export.

**Acceptance criteria:** The downloaded file contains the approved version, is readable, and does not silently include unapproved changes.

### Feature 8 — Session states and recovery

**User value:** Understand progress and recover from failed analysis.

- Show explicit states for job extraction, requirement analysis, comparison, draft generation, and export.
- Support retry for recoverable failures without losing user-entered or reviewed content.
- Preserve the session if the user navigates away and returns.
- Provide actionable errors for unsupported URLs, extraction failures, and unavailable AI services.

**Acceptance criteria:** A failed step is visible and retryable; earlier completed steps and user edits remain available.

## Technical and data features

- Add owner-scoped records for job targets, reviewed job text, analysis runs, requirement evidence, suggestions, and tailored resume versions.
- Store immutable source references: resume profile version, job text snapshot, and prompt/model version used for each analysis.
- Keep URL extraction behind a provider interface. Restrict schemes to HTTP(S), block local/private network targets, re-check redirects and DNS, and cap response size and duration.
- Keep long-running extraction and generation off request handlers using the existing worker pattern; expose progress/status to the workspace.
- Send redacted resume content to model providers where possible. Do not put raw resume content or contact details into logs or traces.
- Enforce user ownership on every read, update, export, and delete operation.

## Delivery phases

### Phase A — Product shell and job intake

- Build the separate workspace and dashboard entry points.
- Add resume selection and the paste-text job description flow.
- Add same-page URL extraction, extraction preview/editing, and fallback to paste.
- Save a job target and the reviewed text snapshot.

**Exit condition:** A user can start a session with a parsed resume and a verified job description from either input method.

### Phase B — Evidence-backed comparison

- Normalize requirements into a reviewable checklist.
- Compare requirements with resume profile and source evidence.
- Build loading, empty, partial, and failure states.
- Evaluate match quality on a small labeled set before relying on ranking or scores.

**Exit condition:** Users can understand each match and gap and can correct the job requirements before proceeding.

### Phase C — Suggestions and tailored draft

- Generate evidence-grounded suggestions.
- Add accept/edit/skip controls and user confirmation for missing facts.
- Create a structured tailored draft and an edit summary.

**Exit condition:** A user can review every change and save a job-specific draft without changing the original resume.

### Phase D — Export and iteration

- Add DOCX rendering and download.
- Add saved tailored-version history and delete controls.
- Add PDF export if quality checks pass across supported resume content.
- Use user feedback and evaluation results to improve extraction and suggestion quality.

**Exit condition:** A user can download the exact approved document and return to the saved version later.

## Success measures

- Percentage of started sessions that reach a reviewed comparison.
- Percentage of suggestions accepted, edited, and skipped.
- Percentage of tailored drafts successfully exported.
- User-reported usefulness and trust in evidence and suggestions.
- Extraction failure rate and correction rate for URL-imported job descriptions.
- Unsupported-claim rate in generated drafts, with a target of zero in release evaluation.

## Explicitly out of scope for the first release

- Automatically applying to jobs or contacting employers.
- Crawling multiple pages from a job URL.
- Claiming guaranteed ATS ranking or interview outcomes.
- Automatically adding qualifications that do not appear in the resume or user-confirmed facts.
- Building a general-purpose chat assistant as a replacement for the guided workflow.
