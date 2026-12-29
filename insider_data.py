"""Download SEC insider-trading data sets and extract open-market purchases.

Source: SEC "Insider Transactions Data Sets" (Forms 3/4/5, one zip per quarter).
Output: data/insider_purchases.csv - one row per open-market purchase (transaction code P)
of common stock reported on Form 4.

Usage:  uv run insider_data.py                 # 2020q1 .. latest available
        uv run insider_data.py --start 2023q1
"""
import argparse
import io
import os
import re
import time
import urllib.error
import urllib.request
import zipfile
from datetime import date

import pandas as pd
from dotenv import load_dotenv

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data", "insider_purchases.csv")
URL = "https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/{q}_form345.zip"
SYMBOL_RE = re.compile(r"^[A-Z]{1,5}(\.[A-Z])?$")

load_dotenv(os.path.join(HERE, ".env"))
contact = os.getenv("SEC_CONTACT_EMAIL")
if not contact:
    raise SystemExit("Add SEC_CONTACT_EMAIL to .env (the SEC requires a contact address).")
HEADERS = {"User-Agent": f"PersonalTradingResearch {contact}"}


def quarters(start):
    y, q = int(start[:4]), int(start[-1])
    today = date.today()
    while (y, q) <= (today.year, (today.month - 1) // 3 + 1):
        yield f"{y}q{q}"
        y, q = (y + 1, 1) if q == 4 else (y, q + 1)


def read_tsv(z, name, cols):
    with z.open(name) as f:
        df = pd.read_csv(f, sep="\t", dtype=str, usecols=lambda c: c in cols, quoting=3,
                         on_bad_lines="skip", encoding="latin-1")
    return df.reindex(columns=cols)  # columns added in later years (e.g. AFF10B5ONE, 2023) come back empty


def purchases_from_zip(blob):
    z = zipfile.ZipFile(io.BytesIO(blob))
    sub = read_tsv(z, "SUBMISSION.tsv", ["ACCESSION_NUMBER", "FILING_DATE", "DOCUMENT_TYPE",
                                         "ISSUERNAME", "ISSUERTRADINGSYMBOL", "AFF10B5ONE"])
    own = read_tsv(z, "REPORTINGOWNER.tsv", ["ACCESSION_NUMBER", "RPTOWNERCIK", "RPTOWNERNAME",
                                            "RPTOWNER_RELATIONSHIP", "RPTOWNER_TITLE"])
    tr = read_tsv(z, "NONDERIV_TRANS.tsv", ["ACCESSION_NUMBER", "SECURITY_TITLE", "TRANS_DATE", "TRANS_CODE",
                                           "TRANS_SHARES", "TRANS_PRICEPERSHARE", "TRANS_ACQUIRED_DISP_CD"])
    tr = tr[(tr["TRANS_CODE"] == "P") & (tr["TRANS_ACQUIRED_DISP_CD"] == "A")
            & tr["SECURITY_TITLE"].str.contains("common|ordinary|class a|class b", case=False, na=False)]
    sub = sub[sub["DOCUMENT_TYPE"] == "4"]
    # A filing can list several owners (e.g. a fund and its manager); keep the first to avoid double counting.
    own = own.drop_duplicates("ACCESSION_NUMBER")
    df = tr.merge(sub, on="ACCESSION_NUMBER").merge(own, on="ACCESSION_NUMBER", how="left")
    df["shares"] = pd.to_numeric(df["TRANS_SHARES"], errors="coerce")
    df["price"] = pd.to_numeric(df["TRANS_PRICEPERSHARE"], errors="coerce")
    df["symbol"] = df["ISSUERTRADINGSYMBOL"].str.strip().str.upper()
    df = df[(df["shares"] > 0) & (df["price"] > 0) & df["symbol"].str.match(SYMBOL_RE, na=False)]
    return pd.DataFrame({
        "accession": df["ACCESSION_NUMBER"],
        "filing_date": pd.to_datetime(df["FILING_DATE"], format="%d-%b-%Y", errors="coerce"),
        "trans_date": pd.to_datetime(df["TRANS_DATE"], format="%d-%b-%Y", errors="coerce"),
        "symbol": df["symbol"],
        "issuer": df["ISSUERNAME"],
        "owner_cik": df["RPTOWNERCIK"],
        "owner": df["RPTOWNERNAME"],
        "relationship": df["RPTOWNER_RELATIONSHIP"].fillna(""),
        "title": df["RPTOWNER_TITLE"].fillna(""),
        "shares": df["shares"],
        "price": df["price"],
        "value": df["shares"] * df["price"],
        "plan_10b5_1": df["AFF10B5ONE"].fillna("0").isin(["1", "true", "True"]),
    }).dropna(subset=["filing_date"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", default="2020q1")
    args = parser.parse_args()
    frames = []
    for q in quarters(args.start):
        try:
            with urllib.request.urlopen(urllib.request.Request(URL.format(q=q), headers=HEADERS), timeout=120) as r:
                blob = r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                print(f"{q}: not published yet")
                continue
            raise
        df = purchases_from_zip(blob)
        print(f"{q}: {len(df):>6} purchases")
        frames.append(df)
        time.sleep(0.5)  # stay well under the SEC's 10 requests/second limit
    out = pd.concat(frames).drop_duplicates(["accession", "owner_cik", "trans_date", "shares", "price"])
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    out.sort_values("filing_date").to_csv(OUT, index=False)
    print(f"Saved {len(out)} purchases ({out['symbol'].nunique()} symbols) to {OUT}")


if __name__ == "__main__":
    main()
