from fastapi import FastAPI, UploadFile, File, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
import pandas as pd
import httpx
import re
import asyncio
import uuid
import os
import json
from bs4 import BeautifulSoup
from typing import Optional
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="Company Data Finder API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory job store (use Redis for production)
jobs = {}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}

# ─── Domain guesser ──────────────────────────────────────────────────────────

def guess_domains(company_name: str) -> list[str]:
    """Generate candidate domains from a company name."""
    name = company_name.lower().strip()
    # Remove common suffixes
    for suffix in [" inc", " llc", " ltd", " corp", " co", " limited",
                   " group", " holdings", " international", " services",
                   " insurance", " & co", " and co"]:
        name = name.replace(suffix, "")
    # Clean to slug
    slug = re.sub(r"[^a-z0-9\s]", "", name).strip()
    slug = re.sub(r"\s+", "", slug)          # no spaces version
    slug_dash = re.sub(r"\s+", "-", re.sub(r"[^a-z0-9\s]", "", name).strip())

    tlds = [".com", ".net", ".org", ".co", ".io"]
    candidates = []
    for tld in tlds:
        candidates.append(slug + tld)
        if slug_dash != slug:
            candidates.append(slug_dash + tld)
    return candidates

# ─── Domain verifier ─────────────────────────────────────────────────────────

async def verify_domain(domain: str, client: httpx.AsyncClient) -> Optional[str]:
    """Try http and https, return working URL or None."""
    for scheme in ["https://", "http://"]:
        url = scheme + domain
        try:
            r = await client.get(url, timeout=6, follow_redirects=True)
            if r.status_code < 400:
                return str(r.url)  # return final URL after redirects
        except Exception:
            pass
    return None

# ─── Contact scraper ─────────────────────────────────────────────────────────

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
PHONE_RE = re.compile(
    r"(\+?\d[\d\s\-().]{7,}\d)"
)

def extract_from_html(html: str, base_url: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    # Remove scripts/styles
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    text = soup.get_text(separator=" ", strip=True)

    # Emails
    emails = list(set(EMAIL_RE.findall(text)))
    # Filter out image/file emails
    emails = [e for e in emails if not any(e.endswith(x) for x in
              [".png", ".jpg", ".svg", ".gif", ".webp", ".css", ".js"])]

    # Phones
    raw_phones = PHONE_RE.findall(text)
    phones = []
    for p in raw_phones:
        digits = re.sub(r"\D", "", p)
        if 7 <= len(digits) <= 15:
            phones.append(p.strip())
    phones = list(set(phones))[:3]

    # Address — look for schema.org or common patterns
    address = ""
    addr_tag = soup.find(attrs={"itemprop": "address"})
    if addr_tag:
        address = addr_tag.get_text(separator=", ", strip=True)
    if not address:
        # Look for address-like blocks
        for tag in soup.find_all(["p", "div", "span", "address"]):
            t = tag.get_text(separator=" ", strip=True)
            if re.search(r"\d{3,}.*?(street|st|avenue|ave|road|rd|blvd|lane|ln|drive|dr)", t, re.I):
                address = t[:200]
                break

    # Social links
    social = {}
    for a in soup.find_all("a", href=True):
        href = a["href"].lower()
        if "linkedin.com" in href and "linkedin" not in social:
            social["linkedin"] = a["href"]
        elif "facebook.com" in href and "facebook" not in social:
            social["facebook"] = a["href"]
        elif "twitter.com" in href or "x.com" in href:
            if "twitter" not in social:
                social["twitter"] = a["href"]
        elif "instagram.com" in href and "instagram" not in social:
            social["instagram"] = a["href"]

    return {
        "email": emails[0] if emails else "",
        "all_emails": ", ".join(emails[:3]),
        "phone": phones[0] if phones else "",
        "all_phones": ", ".join(phones),
        "address": address,
        "linkedin": social.get("linkedin", ""),
        "facebook": social.get("facebook", ""),
        "twitter": social.get("twitter", ""),
    }

async def scrape_company(company_name: str, fields: list[str], client: httpx.AsyncClient) -> dict:
    result = {
        "company_name": company_name,
        "website": "",
        "email": "",
        "phone": "",
        "address": "",
        "linkedin": "",
        "facebook": "",
        "twitter": "",
        "status": "not found",
    }

    domains = guess_domains(company_name)
    live_url = None

    for domain in domains:
        live_url = await verify_domain(domain, client)
        if live_url:
            result["website"] = live_url
            result["status"] = "found"
            break

    if not live_url:
        return result

    # Pages to scrape for contact info
    contact_pages = [live_url, live_url.rstrip("/") + "/contact",
                     live_url.rstrip("/") + "/contact-us",
                     live_url.rstrip("/") + "/about"]

    combined = {}
    for page_url in contact_pages[:2]:  # limit to 2 pages per company
        try:
            r = await client.get(page_url, timeout=8, follow_redirects=True)
            if r.status_code < 400:
                data = extract_from_html(r.text, page_url)
                # Merge — prefer non-empty values
                for k, v in data.items():
                    if v and not combined.get(k):
                        combined[k] = v
        except Exception:
            pass

    result.update(combined)

    has_contact = any(result.get(f) for f in ["email", "phone", "address"])
    result["status"] = "full" if has_contact else "website only"
    return result

# ─── Background job processor ────────────────────────────────────────────────

async def process_job(job_id: str, companies: list[str], fields: list[str]):
    jobs[job_id]["status"] = "running"
    results = []
    total = len(companies)

    limits = httpx.Limits(max_connections=15, max_keepalive_connections=10)
    async with httpx.AsyncClient(headers=HEADERS, limits=limits) as client:
        # Process in batches of 10 concurrently
        batch_size = 10
        for i in range(0, total, batch_size):
            batch = companies[i:i+batch_size]
            tasks = [scrape_company(name, fields, client) for name in batch]
            batch_results = await asyncio.gather(*tasks, return_exceptions=True)

            for name, res in zip(batch, batch_results):
                if isinstance(res, Exception):
                    results.append({"company_name": name, "status": "error", "website": "",
                                    "email": "", "phone": "", "address": "", "linkedin": ""})
                else:
                    results.append(res)

            jobs[job_id]["progress"] = len(results)
            jobs[job_id]["results"] = results
            jobs[job_id]["done"] = len(results)
            logger.info(f"Job {job_id}: {len(results)}/{total}")
            await asyncio.sleep(0.3)

    jobs[job_id]["status"] = "complete"
    jobs[job_id]["results"] = results

# ─── Routes ──────────────────────────────────────────────────────────────────

@app.get("/")
def root():
    return {"message": "Company Data Finder API is running"}

@app.post("/start-job")
async def start_job(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    column: str = "0",
    fields: str = "website,email,phone,address,linkedin"
):
    contents = await file.read()
    # Parse file
    import io
    if file.filename.endswith(".csv"):
        df = pd.read_csv(io.BytesIO(contents))
    else:
        df = pd.read_excel(io.BytesIO(contents))

    col_idx = int(column) if column.isdigit() else 0
    companies = df.iloc[:, col_idx].dropna().astype(str).tolist()
    companies = [c.strip() for c in companies if c.strip()]

    field_list = fields.split(",")
    job_id = str(uuid.uuid4())[:8]
    jobs[job_id] = {
        "status": "queued",
        "total": len(companies),
        "done": 0,
        "progress": 0,
        "results": [],
        "companies": companies,
    }

    background_tasks.add_task(process_job, job_id, companies, field_list)
    return {"job_id": job_id, "total": len(companies)}

@app.get("/job/{job_id}")
def get_job(job_id: str):
    job = jobs.get(job_id)
    if not job:
        return {"error": "Job not found"}
    return {
        "status": job["status"],
        "total": job["total"],
        "done": job["done"],
        "results": job["results"],
    }

@app.get("/job/{job_id}/download")
def download_job(job_id: str):
    job = jobs.get(job_id)
    if not job or not job["results"]:
        return {"error": "No results yet"}
    df = pd.DataFrame(job["results"])
    path = f"/tmp/results_{job_id}.xlsx"
    df.to_excel(path, index=False)
    return FileResponse(path, filename=f"company_data_{job_id}.xlsx",
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
