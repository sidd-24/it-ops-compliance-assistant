import os
import uuid

import httpx
import streamlit as st

API_URL = os.getenv("API_URL", "http://localhost:8000")

ROLE_LABELS = {
    "viewer": "👀 Viewer",
    "it_ops": "🛠️ IT Operations",
    "compliance_officer": "🛡️ Compliance Officer",
    "auditor": "🔍 Auditor",
}
EXAMPLES = {
    "viewer": ["Which assets expire in the next 30 days and who owns them?",
               "Show me all high-criticality servers."],
    "it_ops": ["What are the delivery KPIs for all projects over the last 30 days?",
               "Which open tickets in PAY have breached their SLA?",
               "Draft a ticket to renew the licenses that already expired."],
    "compliance_officer": ["Which ISO 27001 findings are overdue?",
                           "Which Annex A controls need attention?",
                           "What is the status of control A.8.8?"],
    "auditor": ["How many remediation drafts are waiting for approval?",
                "Which compliance findings were closed late?",
                "Compare SLA performance across CLOUD, PAY and ERP."],
}

st.set_page_config(page_title="IT Ops & Compliance Assistant", page_icon="🛡️", layout="wide")


@st.cache_data(ttl=300)
def load_roles() -> dict:
    return httpx.get(f"{API_URL}/roles", timeout=10).json()


with st.sidebar:
    st.header("Who are you?")
    role = st.radio("Role", list(ROLE_LABELS), format_func=ROLE_LABELS.get, key="role")
    try:
        roles = load_roles()
        st.caption(roles[role]["description"])
        st.markdown("**Tools this role may use**")
        st.markdown("\n".join(f"- `{t}`" for t in roles[role]["tools"]))
    except httpx.HTTPError:
        st.error(f"API not reachable at {API_URL}. Start it with `uvicorn app.api:app`.")
    st.markdown("---")
    if st.button("New conversation"):
        st.session_state.pop("history", None)
        st.session_state.pop("session_id", None)
    st.caption("Switching role starts a separate conversation: answers seen by one role never carry over to another.")

st.title("🛡️ IT Operations & Compliance Assistant")
st.caption("Asset register · ISO/IEC 27001:2022 findings · Jira delivery KPIs. Every tool call is audit-logged.")

st.session_state.setdefault("session_id", uuid.uuid4().hex)
history = st.session_state.setdefault("history", {})
messages = history.setdefault(role, [])


def show_tools(tools: list[dict]):
    if not tools:
        return
    with st.expander(f"🔧 {len(tools)} tool call(s)"):
        for t in tools:
            icon = "✅" if t["success"] else "⛔"
            count = f" → {t['result_count']} rows" if t.get("result_count") is not None else ""
            st.markdown(f"{icon} `{t['tool']}` {t['arguments'] or ''}{count}")
            if t.get("error"):
                st.caption(t["error"])


for m in messages:
    with st.chat_message(m["role"]):
        st.markdown(m["content"])
        show_tools(m.get("tools", []))

if not messages:
    st.markdown("**Try asking:**")
    cols = st.columns(len(EXAMPLES[role]))
    for col, example in zip(cols, EXAMPLES[role]):
        if col.button(example, use_container_width=True):
            st.session_state["pending"] = example

prompt = st.chat_input("Ask about assets, compliance findings or delivery KPIs…") or st.session_state.pop("pending", None)

if prompt:
    messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)
    with st.chat_message("assistant"):
        with st.spinner("Checking the systems…"):
            try:
                response = httpx.post(
                    f"{API_URL}/chat",
                    json={"message": prompt, "session_id": st.session_state["session_id"]},
                    headers={"X-Role": role},
                    timeout=180,
                )
                if response.status_code == 200:
                    data = response.json()
                    answer, tools = data["answer"], data["tools_used"]
                else:
                    answer, tools = f"⚠️ {response.json().get('detail', response.text)}", []
            except httpx.HTTPError as exc:
                answer, tools = f"⚠️ Could not reach the API at {API_URL}: {exc}", []
        st.markdown(answer)
        show_tools(tools)
    messages.append({"role": "assistant", "content": answer, "tools": tools})
