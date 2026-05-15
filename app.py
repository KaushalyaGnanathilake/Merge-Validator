import time
import base64
import concurrent.futures
from datetime import datetime

import urllib3

import requests
import streamlit as st

# Corporate networks often use SSL inspection proxies with self-signed certs.
# Disable verification and silence the resulting warnings.
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
SSL_VERIFY = False

# ── Page config (must be first Streamlit call) ────────────────────────────────
st.set_page_config(page_title="Merge Validator", page_icon="🔍", layout="centered")



# ── Credentials ───────────────────────────────────────────────────────────────
# Store secrets in .streamlit/secrets.toml (never commit that file).
# Keys: JIRA_EMAIL, JIRA_TOKEN, BITBUCKET_EMAIL, BITBUCKET_TOKEN
JIRA_EMAIL      = st.secrets["JIRA_EMAIL"]
JIRA_TOKEN      = st.secrets["JIRA_TOKEN"]
BITBUCKET_EMAIL = st.secrets["BITBUCKET_EMAIL"]
BITBUCKET_TOKEN = st.secrets["BITBUCKET_TOKEN"]

JIRA_DOMAIN         = st.secrets["JIRA_DOMAIN"]
BITBUCKET_WORKSPACE = st.secrets["BITBUCKET_WORKSPACE"]
BITBUCKET_REPO      = st.secrets["BITBUCKET_REPO"]
GRAFANA_URL         = st.secrets["GRAFANA_URL"]

# ── Environment map ───────────────────────────────────────────────────────────
ENVIRONMENT_MAP: dict[str, list[dict]] = {
    "master":       [{"name": "Master-BNT-CMB", "bucket": "ifsmasterbndbntcmb"},
                     {"name": "Master-BNT-LKP", "bucket": "ifsmasterbndbntlkp"}],
    "release/26.1": [{"name": "26R1-BNT-CMB",   "bucket": "ifs26r1bndbntcmb"},
                     {"name": "26R1-BNT-LKP",   "bucket": "ifs26r1bndbntlkp"}],
    "release/25.2": [{"name": "25R2-BNT-CMB",   "bucket": "ifs25r2bndbntcmb"},
                     {"name": "25R2-BNT-LKP",   "bucket": "ifs25r2bndbntlkp"}],
    "release/25.1": [{"name": "25R1-BNT-CMB",   "bucket": "ifs25r1bndbntcmb"},
                     {"name": "25R1-BNT-LKP",   "bucket": "ifs25r1bndbntlkp"}],
    "release/24.2": [{"name": "24R2-BNT-CMB",   "bucket": "ifs24r2bndbntcmb"},
                     {"name": "24R2-BNT-LKP",   "bucket": "ifs24r2bndbntlkp"}],
    "release/24.1": [{"name": "24R1-BNT-CMB",   "bucket": "ifs24r1bndbntcmb"},
                     {"name": "24R1-BNT-LKP",   "bucket": "ifs24r1bndbntlkp"}],
    "release/23.2": [{"name": "23R2-BNT-CMB",   "bucket": "ifs23r2bndbntcmb"},
                     {"name": "23R2-BNT-LKP",   "bucket": "ifs23r2bndbntlkp"}],
}

BRANCH_DISPLAY = {
    "master":       "Master BNT",
    "release/26.1": "26R1 BNT",
    "release/25.2": "25R2 BNT",
    "release/25.1": "25R1 BNT",
    "release/24.2": "24R2 BNT",
    "release/24.1": "24R1 BNT",
    "release/23.2": "23R2 BNT",
}

# ── API helpers ───────────────────────────────────────────────────────────────
def _jira_headers() -> dict:
    token = base64.b64encode(f"{JIRA_EMAIL}:{JIRA_TOKEN}".encode()).decode()
    return {"Authorization": f"Basic {token}", "Accept": "application/json"}


def _bb_headers() -> dict:
    token = base64.b64encode(f"{BITBUCKET_EMAIL}:{BITBUCKET_TOKEN}".encode()).decode()
    return {"Authorization": f"Basic {token}", "Accept": "application/json"}


def fetch_pr_links(issue_key: str) -> dict:
    issue_url = f"https://{JIRA_DOMAIN}/rest/api/3/issue/{issue_key}"
    r = requests.get(issue_url, headers=_jira_headers(), timeout=30, verify=SSL_VERIFY)
    if not r.ok:
        raise RuntimeError(f"Failed to fetch Jira issue: HTTP {r.status_code}")
    issue = r.json()

    dev_url = (
        f"https://{JIRA_DOMAIN}/rest/dev-status/1.0/issue/detail"
        f"?issueId={issue['id']}&applicationType=bitbucket&dataType=pullrequest"
    )
    d = requests.get(dev_url, headers=_jira_headers(), timeout=30, verify=SSL_VERIFY)
    if not d.ok:
        raise RuntimeError(f"Failed to fetch dev status: HTTP {d.status_code}")
    dev = d.json()

    pull_requests = []
    if dev.get("detail"):
        pull_requests = dev["detail"][0].get("pullRequests", [])

    return {
        "issueKey": issue_key,
        "summary":  issue["fields"]["summary"],
        "status":   issue["fields"]["status"]["name"],
        "pullRequests": pull_requests,
    }


def _fetch_bb_pr_dest_branch(pr_id: str) -> str:
    url = (
        f"https://api.bitbucket.org/2.0/repositories"
        f"/{BITBUCKET_WORKSPACE}/{BITBUCKET_REPO}/pullrequests/{pr_id}"
    )
    r = requests.get(url, headers=_bb_headers(), timeout=30, verify=SSL_VERIFY)
    if not r.ok:
        raise RuntimeError("Failed to fetch PR details from Bitbucket")
    return r.json()["destination"]["branch"]["name"]


def _fetch_bb_pr_commits(pr_id: str) -> list:
    url = (
        f"https://api.bitbucket.org/2.0/repositories"
        f"/{BITBUCKET_WORKSPACE}/{BITBUCKET_REPO}/pullrequests/{pr_id}/commits"
    )
    r = requests.get(url, headers=_bb_headers(), timeout=30, verify=SSL_VERIFY)
    if not r.ok:
        raise RuntimeError("Failed to fetch PR commits")
    return r.json()["values"]


def _fetch_commit(commit_id: str) -> dict:
    url = (
        f"https://api.bitbucket.org/2.0/repositories"
        f"/{BITBUCKET_WORKSPACE}/{BITBUCKET_REPO}/commit/{commit_id}"
    )
    r = requests.get(url, headers=_bb_headers(), timeout=30, verify=SSL_VERIFY)
    if not r.ok:
        raise RuntimeError(f"Failed to fetch commit {commit_id[:7]}: HTTP {r.status_code}")
    d = r.json()
    return {
        "hash":    d["hash"],
        "date":    d["date"],
        "message": d.get("message", ""),
        "author":  (d.get("author") or {}).get("user", {}).get("display_name")
                   or (d.get("author") or {}).get("raw", "Unknown"),
    }


def _fetch_last_build_commit(bucket: str) -> str:
    now = int(time.time() * 1000)
    one_hour_ago = now - 3_600_000
    payload = {
        "queries": [{
            "datasource":   {"type": "influxdb", "uid": "1soRRgInk"},
            "query": (
                f'from(bucket: "{bucket}")\r\n'
                f'  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\r\n'
                f'  |> filter(fn: (r) => r["_measurement"] == "env_commit_history")\r\n'
                f'  |> filter(fn: (r) => r["env_id"] == "{bucket}")\r\n'
                f'  |> aggregateWindow(every: v.windowPeriod, fn: last, createEmpty: false)\r\n'
                f'  |> yield(name: "last")'
            ),
            "refId":        "A",
            "datasourceId": 6,
            "intervalMs":   360000,
            "maxDataPoints": 306,
        }],
        "from": str(one_hour_ago),
        "to":   str(now),
    }
    r = requests.post(GRAFANA_URL, json=payload,
                      headers={"Content-Type": "application/json"}, timeout=30, verify=SSL_VERIFY)
    if not r.ok:
        raise RuntimeError(f"Failed to fetch last build commit: HTTP {r.status_code}")

    data = r.json()
    frames = (data.get("results", {}).get("A", {}).get("frames")
              or data.get("A", {}).get("frames"))
    if not frames:
        raise RuntimeError("Unexpected API response structure")

    commit_frame = next(
        (f for f in frames
         if any(field["name"] == "commit_hash" for field in f["schema"]["fields"])),
        None,
    )
    if not commit_frame or not commit_frame["data"]["values"][1]:
        raise RuntimeError("No commit hash found in the response")

    hashes = commit_frame["data"]["values"][1]
    return hashes[-1]


def _check_commit_in_env(commit_id: str, env: dict) -> dict:
    try:
        deployed_hash = _fetch_last_build_commit(env["bucket"])
        my_commit     = _fetch_commit(commit_id)
        dep_commit    = _fetch_commit(deployed_hash)

        def _parse(dt_str: str) -> datetime:
            return datetime.fromisoformat(dt_str.replace("Z", "+00:00"))

        my_dt  = _parse(my_commit["date"])
        dep_dt = _parse(dep_commit["date"])
        is_deployed = my_dt <= dep_dt

        diff_s = int(abs((my_dt - dep_dt).total_seconds()))
        days, rem = divmod(diff_s, 86400)
        hours, rem = divmod(rem, 3600)
        minutes = rem // 60

        if days:
            time_msg = f"{days} day(s), {hours} hour(s)"
        elif hours:
            time_msg = f"{hours} hour(s), {minutes} minute(s)"
        else:
            time_msg = f"{minutes} minute(s)"

        return {
            "environment":       env["name"],
            "isDeployed":        is_deployed,
            "timeMessage":       time_msg,
            "direction":         "before" if is_deployed else "after",
            "myCommitData":      my_commit,
            "deployedCommitData": dep_commit,
        }
    except Exception as exc:
        return {"environment": env["name"], "error": str(exc)}


def check_pr_in_environment(pr_id: str) -> dict:
    dest_branch  = _fetch_bb_pr_dest_branch(pr_id)
    environments = ENVIRONMENT_MAP.get(dest_branch, [])

    if not environments:
        supported = ", ".join(ENVIRONMENT_MAP.keys())
        return {
            "error": (
                f'Branch "{dest_branch}" is not mapped to any BNT environment.\n'
                f"Supported branches: {supported}"
            ),
            "branch": dest_branch,
        }

    commits = _fetch_bb_pr_commits(pr_id)
    if not commits:
        return {"error": "No commits found in this PR.", "branch": dest_branch}

    commit_id = commits[0]["hash"]

    with concurrent.futures.ThreadPoolExecutor() as pool:
        results = list(pool.map(lambda e: _check_commit_in_env(commit_id, e), environments))

    return {"branch": dest_branch, "commitId": commit_id, "results": results}


# ── UI helpers ────────────────────────────────────────────────────────────────
def _render_env_results(result: dict) -> None:
    if "error" in result and "results" not in result:
        st.error(f"**Error:** {result['error']}")
        return

    branch    = result.get("branch", "")
    commit_id = result.get("commitId", "")
    results   = result.get("results", [])
    branch_display = BRANCH_DISPLAY.get(branch, branch)

    all_deployed = all(not r.get("error") and r.get("isDeployed") for r in results)
    some_deployed = any(not r.get("error") and r.get("isDeployed") for r in results)
    has_errors   = any(r.get("error") for r in results)

    if has_errors and not some_deployed:
        icon = "❌"
        title = f"Error checking {branch_display} environments"
        title_color = "#ff4b4b"
    elif all_deployed:
        icon = "✅"
        title = f"Available in {branch_display} environments"
        title_color = "#21c354"
    elif some_deployed:
        icon = "⚠️"
        title = f"Partially deployed to {branch_display} environments"
        title_color = "#ffa421"
    else:
        icon = "⚠️"
        title = f"Not yet available in {branch_display} environments"
        title_color = "#ffa421"

    st.markdown(
        f'<span style="color:{title_color};font-weight:700;">{icon} {title}</span>  \n'
        f'<span style="color:white;">Branch: {branch} | Commit: {commit_id[:7]}</span>',
        unsafe_allow_html=True
    )

    for r in results:
        if r.get("error"):
            st.markdown(f"**{r['environment']}:** ❌ {r['error']}")
        elif r["isDeployed"]:
            dep = r["deployedCommitData"]
            st.markdown(
                f'<span style="color:#21c354;font-weight:700;">{r["environment"]}: ✅ Available</span>  \n'
                f'Commit made **{r["timeMessage"]}** {r["direction"]} last deployment  \n'
                f'Last deployed: <span style="color:white;">{dep["hash"][:7]}</span> on {dep["date"]}',
                unsafe_allow_html=True
            )
        else:
            dep = r["deployedCommitData"]
            st.markdown(
                f'**{r["environment"]}:** ⏳ Not yet available  \n'
                f'Commit made **{r["timeMessage"]}** {r["direction"]} last deployment  \n'
                f'Last deployed: <span style="color:white;">{dep["hash"][:7]}</span> on {dep["date"]}',
                unsafe_allow_html=True
            )


# ── Session state ─────────────────────────────────────────────────────────────
for _key, _default in [("pr_data", None), ("env_results", {}), ("last_key", "")]:
    if _key not in st.session_state:
        st.session_state[_key] = _default

# ── Page layout ───────────────────────────────────────────────────────────────
st.title("🔍 Merge Validator")
st.caption(
    "Enter a Jira ID to fetch all linked Pull Requests. "
    "For merged PRs, check whether they are available in the BNT environment."
)

with st.form("fetch_form"):
    raw_input = st.text_input("Enter Jira ID", placeholder="FIZ-40446")
    submitted = st.form_submit_button("Fetch PR Links", type="primary")

if submitted and raw_input:
    issue_key = raw_input.strip().upper()
    if issue_key != st.session_state.last_key:
        st.session_state.env_results = {}   # clear old env results on new search
    st.session_state.last_key = issue_key
    with st.spinner("Fetching PR links…"):
        try:
            st.session_state.pr_data = fetch_pr_links(issue_key)
        except Exception as exc:
            st.error(f"**Error:** {exc}")
            st.session_state.pr_data = None

# ── Results ───────────────────────────────────────────────────────────────────
if st.session_state.pr_data:
    data = st.session_state.pr_data
    prs  = sorted(
        data["pullRequests"],
        key=lambda p: {"MERGED": 0, "OPEN": 1, "DECLINED": 2}.get(p["status"], 3),
    )

    # Summary metrics
    st.divider()
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total PRs",  len(prs))
    c2.metric("Merged",     sum(1 for p in prs if p["status"] == "MERGED"))
    c3.metric("Open",       sum(1 for p in prs if p["status"] == "OPEN"))
    c4.metric("Declined",   sum(1 for p in prs if p["status"] == "DECLINED"))

    st.subheader("📦 Pull Requests")

    if not prs:
        st.info("No pull requests found for this Jira issue.")
    else:
        for idx, pr in enumerate(prs):
            with st.container(border=True):
                # Title + link
                st.markdown(f"**{pr['name']}**")
                st.markdown(f"[{pr['url']}]({pr['url']})")

                # Status badge + author
                status = pr["status"]
                col_status, col_author = st.columns([3, 5])
                with col_status:
                    if status == "MERGED":
                        st.markdown("✅ **MERGED**")
                    elif status == "OPEN":
                        st.markdown('🔵 <span style="color:white;">OPEN</span>', unsafe_allow_html=True)
                    else:
                        st.error("DECLINED", icon="🔴")
                with col_author:
                    author = pr.get("author", {}).get("name", "Unknown")
                    st.caption(f"👤 {author}")

                # Reviewers
                reviewers = pr.get("reviewers") or []
                if reviewers:
                    reviewer_parts = [
                        f"✓ {r['name']}" if r.get("approved") else f"⏳ {r['name']}"
                        for r in reviewers
                    ]
                    st.caption("Reviewers: " + " | ".join(reviewer_parts))

                # Environment check (MERGED PRs only)
                if status == "MERGED":
                    pr_id = str(pr["id"])

                    # Show previous result if available
                    if idx in st.session_state.env_results:
                        _render_env_results(st.session_state.env_results[idx])

                    btn_label = (
                        "Re-check Availability"
                        if idx in st.session_state.env_results
                        else "Check Availability"
                    )
                    if st.button(btn_label, key=f"check_{pr_id}_{idx}", type="primary"):
                        with st.spinner(f"Checking availability for PR #{pr_id}…"):
                            try:
                                result = check_pr_in_environment(pr_id)
                            except Exception as exc:
                                result = {"error": str(exc)}
                        st.session_state.env_results[idx] = result
                        st.rerun()
