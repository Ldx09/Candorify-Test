# Candorify

**Every error is your money.** Candorify is a free web app that helps patients catch medical bill errors before they pay. It explains every billing code in plain words, flags possible errors, and writes the letter to question them.

**Try it:** https://ldx09.github.io/Candorify-Test/frontend/home.html

NJIT IT 491 Capstone, Fall 2026. Built by Mariz Masoud (founder & PM), Vrajesh Shah (back end), Nathalie Cuartas (database) and Matthew Cepeda (testing & research).

---

## The problem

- Up to 80% of medical bills may contain an error.
- Bills arrive as codes like `85025`, and the itemized bill usually isn't sent unless you ask.
- Bill advocates take a share of savings (Resolve's minimum fee is $1,000), so small bills aren't worth it.
- In our survey of 25 patients, most had never questioned a medical bill, because they didn't understand it.

## How it works

| Step | What happens |
|---|---|
| 1. Upload | A PDF or up to 5 phone photos. Personal details are removed first. |
| 2. Explain | Every code in plain words, in 34 languages. |
| 3. Answer | A few quick questions only you'd know, like nights you stayed. "Not sure" is fine. |
| 4. Review | Duplicates, bad math and insurance (EOB) mismatches are flagged. |
| 5. Ask | Pick what to question. Candorify writes the letter; you send it. |
| 6. Extras | Compare to Medicare, a color-coded marked-up PDF, and a financial-assistance check for all 50 states and DC. |

## 9 coded checks, not AI

Errors are found by nine fixed rules in Python (`backend/app/engine/checks/`), so the same bill always gets the same answer and every result can be tested:

1. Possible duplicate charge
2. Line total doesn't match quantity × price
3. Total doesn't match the charges
4. Doesn't match what you told us
5. Payments don't add up
6. You may have overpaid
7. Bill asks for more than your EOB
8. Insurance payment doesn't match your EOB
9. Billed total doesn't match your EOB

AI (Google Gemini) is used only to translate and reword text. It never decides what is wrong with a bill. If Gemini is unavailable, the app uses a backup key, then falls back to English.

## Tech stack

| Part | Technology | Hosted on | Why |
|---|---|---|---|
| Website | HTML, CSS, JavaScript | GitHub Pages | Free, fast static hosting |
| API | Python, FastAPI | Render | Python fits our checks; deploys from GitHub |
| Database | PostgreSQL | Neon | Users, bills and charges are related data; one cloud database our remote team shares |

Also: Stripe (Premium payments, test mode), Brevo (reminder emails), Google sign-in, Gemini (translation, with a backup key).

```
frontend/   website pages (home, check a bill, letters, code lookup, pricing...)
backend/
  app/engine/       the 9 checks
  app/translation/  code lookup + Gemini translation
  app/letters/      letters and the marked-up PDF
  app/api/routes/   API endpoints
  data/             code lists, Medicare prices, test bills and answer keys
  tests/            automated tests
  scripts/          evaluation and demo scripts
docs/SETUP.md       full setup, environment variables and security notes
render.yaml         Render Blueprint for the API
```

## Privacy and security

- **Never shared:** the bill never goes to AI. Only text to translate, with personal details hidden.
- **Deleted:** the PDF right after it's read; the charge list when the review ends or after 30 days.
- **Kept:** the account, the plan and the end-of-use survey, which feeds our public results page.
- Passwords are stored only as bcrypt hashes, with expiring login tokens.
- Every bill route needs a login, and users can only open their own bills.
- HTTPS only, with security headers on every response. Accounts delete in one tap.

## Accessibility

34 languages, skip links, visible keyboard focus, screen-reader status updates, reduced-motion support, and a layout that works on phone and desktop.

## Test results

Results from our pre-final, December 1, 2026:

| Requirement | Input | Expected | Actual | Result |
|---|---|---|---|---|
| Find bill errors | 120 test bills | Match the answer key | 120 of 120 | Pass |
| Read photos | 30 bill photos | Charges read correctly | 30 of 30 | Pass |
| Survive an AI outage | 12 simulated outages | Backup key or English | 12 of 12 | Pass |
| Whole app | 205 automated tests | All pass | 205 of 205 | Pass |

**Found, fixed, retested:** the Letters page failed (error 422) when opened without a bill. We made the bill optional so users can type charges in themselves, and added a test for it (`test_letters_page_works_without_a_bill`).

Run the tests:

```bash
cd backend
pip install -r requirements.txt
pytest
```

## Run it locally

```bash
cd backend
python -m venv .venv
source .venv/bin/activate          # Windows Git Bash: source .venv/Scripts/activate
pip install -r requirements.txt
cp .env.example .env               # then fill in DATABASE_URL and JWT_SECRET
uvicorn server:app --reload --port 8000
```

Check http://127.0.0.1:8000/health, then open `frontend/home.html` with any local web server. The pages use `http://localhost:8000` automatically when run locally.

Keys (database, Gemini, Stripe, Brevo, Google) go only in `.env` locally or in the Render dashboard. Never commit them. See `docs/SETUP.md` for every variable.

## Pricing

- **Basic:** free.
- **Premium:** $49.99/year (changed from $9/month after feedback).
- **Savings fee:** 7%, only when savings on a bill exceed $500.
- **Business:** packages for self-insured employers.

## How we built it

Scrum sprints on GitHub Projects, with a 3–5 hour team meeting and co-working session every week.

- **Sprint 1:** foundations and setup (accounts, database, project structure).
- **Sprints 2–3:** the bill checks and the marked-up bill.
- **Sprint 4:** Premium, the insurance EOB check, and Clara, our FAQ helper.
- **What changed:** after surveying 25 patients in October, we focused on small bills and added phone photos, 34 languages and the $49.99/yr plan.

## Not done yet

- Real payments (Stripe is still in test mode).
- Google sign-in for everyone (Google's app review is still in testing mode).
- A desktop app.

---

Candorify explains bills and suggests questions to ask. It is not medical, legal or financial advice. Only your provider or insurer can confirm a billing error.