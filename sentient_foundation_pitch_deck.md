<div align="center">

# AskTheCompany
## Private document search with answers you can prove

**An open-source assistant that answers questions from a company's own documents, on the company's own servers,
and only from documents the person asking is allowed to read.**

</div>

<div style="page-break-after: always;"></div>

## 1. The Vision
**Strict-rule organisations should be able to use open models too.**

Hospitals, law firms, banks and public bodies hold exactly the documents an AI assistant would help with most, and
are the least able to send them to a hosted AI service. Open-weight models make a local alternative possible, but
only if the software around them respects who may read what, keeps personal data out of places it should not be,
and shows where each answer came from.

**The Mission:** build that software in the open, measure it in public, and say plainly what it does not do yet.

<div style="page-break-after: always;"></div>

## 2. The Problem
**Permissions, privacy and proof.**

1. **Permissions.** A common way to build document search is to put every document into one index. Unless each
   piece of text carries its access rights and every search is filtered on them, the assistant can quote a
   document the person asking could never open.
2. **Privacy.** Names, emails and ID numbers end up in search indexes and question logs, where nobody reviews them.
3. **Proof.** A fluent answer is not a correct one. In regulated work, people need to see the source and need the
   system to refuse when it has none.

Hosted AI services take the documents off the premises. Building a secure local setup takes a team most
organisations do not have.

<div style="page-break-after: always;"></div>

## 3. The Solution: AskTheCompany
**Self-hosted, permission-aware, and every answer cites its source.**

AskTheCompany runs with Docker Compose on the organisation's own machines. It reads PDFs (including scanned pages,
through OCR), Markdown, Slack exports and CSV/Excel files.

**Three pillars:**
1. **Permissions enforced in search.** Each piece of text in the vector database (Qdrant) carries the groups that
   may read it and its workspace. Every search is filtered on both, so the language model is never shown text the
   person asking cannot read. Groups are set when a file is uploaded; replacing a file so that other groups can read
   it needs an explicit confirmation.
2. **Personal data hidden before indexing.** Microsoft Presidio, with the GLiNER model for names, hides names,
   email addresses, phone numbers, card numbers and US social security numbers before text is indexed, and again
   before questions and answers are written to the audit log. If the filter cannot start, nothing is indexed.
3. **Documents and questions stay on your servers.** The models (Llama 3.1 8B through Ollama, BGE-M3, BGE reranker)
   run locally. Installation still downloads the models from the internet; a fully offline install is on the
   roadmap.

<div style="page-break-after: always;"></div>

## 4. How it works
**The engineering beyond calling a model.**

* **Background processing.** Uploads are stored in MinIO and processed by Celery workers, separate from the API that
  answers questions. Failed jobs are retried and then kept in a failed-jobs list that admins can retry. Throughput
  under load has not been measured yet.
* **Versions.** A new upload of a file becomes the current version and the old one leaves search.
* **Search.** BGE-M3 produces a dense vector and a sparse (word-weight) vector for each piece of text. Qdrant
  combines both result lists, a cross-encoder reranker reorders the best 20, and the model reads the top 5, with the
  full surrounding section for the top 3.
* **Splitting documents.** Text is cut into pieces of about 400 tokens that start with their heading path, so
  "Leave policy > India > Maternity" stays attached to its text. Headings are recognised in Markdown and also as
  numbered clauses, bold lines, underlined lines and lines in capitals.
* **Sign-in and audit.** Built-in accounts or OpenID Connect single sign-on (written for Keycloak; other providers
  need one setting added). For built-in accounts, removing someone from a group takes effect on their next request.
  The audit log records who asked what, with personal data hidden, and keeps it for a set period (90 days by
  default).

<div style="page-break-after: always;"></div>

## 5. Answers You Can Check
**Grounding rules, and their limits.**

1. **Confidence cutoff.** If the reranker scores every result below a set threshold, the system says it found
   nothing instead of guessing.
2. **Cited sources only.** The model must cite the file behind each fact, and may cite only files it was shown.
3. **Citation check.** Citations of files that were not retrieved are removed. An answer left with no valid
   citation is replaced by a refusal.

What this does not do yet: it checks that the cited file was retrieved, not that every sentence or figure in the
answer is in it. In one test a smaller model took a salary figure from the wrong row of the right table. Checking
figures against the cited text is on the roadmap.

<div style="page-break-after: always;"></div>

## 6. Why the Sentient Foundation?
**Open, local and measurable.**

AskTheCompany is local, privacy-focused AI built in the open. The code is MIT-licensed. The test sets and the
scripts that produce every number in this deck are in the repository, so anyone can rerun them.

<div style="page-break-after: always;"></div>

## 7. Where It Stands Today
**Working software and measured results.**

Built and working:
* The full stack runs with Docker Compose: FastAPI, Celery, Qdrant, PostgreSQL, Redis (with a semantic cache that
  never crosses workspaces or groups), MinIO, Ollama, and Langfuse and Prometheus for monitoring.
* A Next.js web app and an admin console, single sign-on, workspaces and the audit log.
* More than 200 automated tests, plus GitHub Actions jobs that run the real models on the test sets below.

Measured (CPU only, `llama3.1:8b`):
* **Answers, small set:** 15 of 15 answerable questions answered correctly with a citation, 6 of 6 unanswerable
  ones refused, and no text from a forbidden document reached the model. The set is small and was used while
  fixing problems, so treat it as a regression check, not a benchmark.
* **Search, large set:** a generated company with 368 documents and 247 questions, part of it held out and never
  used for tuning. The text needed for the answer reached the model for 141 of 158 open questions and 58 of 66
  held-out ones.
* **Personal data:** 349 of 351 names hidden on the open set and 347 of 351 on the held-out set, with no fact
  needed for an answer lost.

Not done yet:
* Deleting documents and disabling users. When search is down, the user is told no document matched instead of
  seeing an error.
* The figure check described in section 5.
* An offline install, a GPU setup, and Kubernetes. The provided setup runs on CPU with Docker Compose.
* HTTPS and password-protected internal services are configured and checked, but not yet run end to end.
* Word files, email, and connectors to systems such as Confluence or SharePoint.
* Load, backup and restore tests.
* No compliance certification (HIPAA, SOC 2, GDPR). AskTheCompany supports an organisation's own compliance work;
  it does not replace it.

<div style="page-break-after: always;"></div>

## 8. The $25,000 Grant
**From working prototype to something an organisation can run.**

A $25,000 non-dilutive grant would fund, in this order:
1. **Safe to operate:** delete documents, disable users, show an error when search is down, and run the hardened
   setup (HTTPS, passwords on every internal service) end to end.
2. **Runs anywhere:** a fully offline install for networks with no internet access, and GPU support.
3. **Answers checked further:** check figures against the cited text, and test answers on the large question set.
4. **First connector:** one connection to a document system, chosen with the first organisations that try it.
5. **Proven in use:** load, backup and restore tests, with the results published like the ones above.

Kubernetes support will follow when an organisation needs it.
