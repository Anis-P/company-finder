# Company Data Finder — Like 99finder, but yours

## What this does
- Takes a list of company names (Excel/CSV)
- Guesses their domain (statefarm → statefarm.com)
- Pings the domain to confirm it's live
- Scrapes the website's contact page for email, phone, address, social links
- Returns everything as a downloadable Excel

## How to deploy (FREE — takes 5 minutes)

### Step 1 — Push to GitHub
1. Go to github.com → New repository → name it `company-finder`
2. Upload all files in this folder to that repo

### Step 2 — Deploy backend to Railway
1. Go to railway.app → Sign up free
2. Click "New Project" → "Deploy from GitHub repo"
3. Select your `company-finder` repo
4. Railway auto-detects Python and deploys
5. Go to Settings → Domains → Generate domain
6. Copy your URL e.g. `https://company-finder-production.up.railway.app`

### Step 3 — Use the frontend
1. Open `index.html` in your browser (just double-click it)
2. Paste your Railway URL in the "Backend server URL" field
3. Click "Test connection" → should say Connected
4. Upload your Excel, choose fields, click Find

## Free tier limits
- Railway free tier: 500 hours/month (enough for plenty of lookups)
- No API keys needed
- No credit card needed

## File structure
```
company-finder/
├── app/
│   └── main.py          ← Backend (FastAPI)
├── requirements.txt     ← Python packages
├── Procfile             ← Railway start command
├── railway.toml         ← Railway config
├── index.html           ← Frontend (open in browser)
└── README.md
```

## How it works (same as 99finder)
1. Company name → clean slug → guess domain (companyname.com)
2. HTTP ping → verify domain is live
3. Scrape homepage + /contact page → extract email, phone, address
4. Regex patterns find emails and phone numbers
5. Schema.org tags used for structured address data
6. Returns results in real-time, downloadable as Excel
