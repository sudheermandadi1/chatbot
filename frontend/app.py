
import logging

import httpx
import streamlit as st

from api_client import (
    API_URL,
    send_message,
    cancel_mutation,
    confirm_mutation,
    login,
    get_me,
    list_mcp_clients, create_mcp_client, list_org_datasets,
    set_dataset_permissions, revoke_dataset_permissions, rotate_mcp_key,
    set_mcp_client_status, list_employees, create_employee, set_employee_status,
)


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

MAX_FILE_SIZE = 20 * 1024 * 1024


st.set_page_config(
    page_title="AI Assistant",
    page_icon="🤖",
    layout="centered",
)

st.title("AI Assistant")
st.caption("Core agent with REST, MCP, and CSV dataset tools")


DEFAULT_STATE = {
    "access_token": None,
    "current_user": None,
    "conversation_id": None,
    "messages": [],
    "activate_dataset_table": None,
    "dataset_id": None,
    "dataset_filename": None,
    "pending_mutation": None,
}

for key, value in DEFAULT_STATE.items():
    if key not in st.session_state:
        st.session_state[key] = value


# Human-user login. The JWT is kept only in this Streamlit session.
if not st.session_state.access_token:
    st.title("AI Assistant")
    st.subheader("Sign in")
    with st.form("login_form"):
        email = st.text_input("Email")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Log in", use_container_width=True)
    if submitted:
        try:
            auth_result = login(email, password)
            st.session_state.access_token = auth_result["access_token"]
            st.session_state.current_user = auth_result.get("user")
            st.rerun()
        except httpx.HTTPStatusError as exc:
            try:
                detail = exc.response.json().get("detail", "Login failed.")
            except (ValueError, AttributeError):
                detail = "Login failed."
            st.error(detail)
        except httpx.RequestError:
            st.error("Could not connect to the backend.")
    st.stop()

# Validate token and refresh the server-authoritative identity.
try:
    st.session_state.current_user = get_me(st.session_state.access_token)
except httpx.HTTPStatusError as exc:
    if exc.response.status_code == 401:
        # Clear everything, so the next person to log in in this browser tab
        # does not see the previous user's chat or dataset.
        for key, value in DEFAULT_STATE.items():
            st.session_state[key] = value
        st.warning("Your session expired. Please log in again.")
        st.rerun()
    raise
except httpx.RequestError:
    st.error("Could not validate your session because the backend is unavailable.")
    st.stop()


with st.sidebar:
    st.caption(
        f"Signed in: {st.session_state.current_user.get('email', '')} "
        f"({st.session_state.current_user.get('role', 'user')})"
    )
    if st.button("Log out", use_container_width=True):
        for key, value in DEFAULT_STATE.items():
            st.session_state[key] = value
        st.rerun()
    st.header("Chat settings")

    if st.button("+ New chat", use_container_width=True):
        st.session_state.conversation_id = None
        st.session_state.messages = []
        st.session_state.pending_mutation = None
        st.rerun()

    st.divider()
    st.subheader("📁 CSV dataset")

    st.caption(
        "Upload a CSV file to PostgreSQL and use it in your conversations."
    )

    uploaded_file = st.file_uploader(
        "Choose a CSV file",
        type=["csv"],
        accept_multiple_files=False,
        help="Maximum file size: 20 MB.",
    )

    if st.button("Upload CSV file", use_container_width=True):
        if uploaded_file is None:
            st.warning("Please select a CSV file first.")
        else:
            try:
                file_bytes = uploaded_file.getvalue()

                if not file_bytes:
                    st.error("The selected CSV file is empty.")

                elif len(file_bytes) > MAX_FILE_SIZE:
                    st.error("The CSV file must be 20 MB or smaller.")

                else:
                    with st.spinner("Uploading CSV to the backend..."):
                        response = httpx.post(
                            f"{API_URL}/datasets/upload",
                            files={
                                "file": (
                                    uploaded_file.name,
                                    file_bytes,
                                    "text/csv",
                                )
                            },
                            headers={
                                "Authorization": (
                                    f"Bearer {st.session_state.access_token}"
                                )
                            },
                            timeout=120.0,
                        )
                        response.raise_for_status()
                        data = response.json()

                    if not isinstance(data, dict):
                        raise ValueError(
                            "The backend returned an invalid upload response."
                        )

                    dataset_id = data.get("dataset_id") or data.get("id")
                    table_name = data.get("table_name")

                    if not dataset_id:
                        raise ValueError(
                            "Upload response is missing dataset_id."
                        )

                    if not table_name:
                        raise ValueError(
                            "Upload response is missing table_name."
                        )

                    st.session_state.dataset_id = str(dataset_id)
                    st.session_state.activate_dataset_table = str(table_name)
                    st.session_state.dataset_filename = (
                        data.get("filename") or uploaded_file.name
                    )
                    st.session_state.pending_mutation = None

                    st.success("CSV uploaded successfully!")

                    st.write(
                        f"**File:** {st.session_state.dataset_filename}"
                    )

                    if data.get("row_count") is not None:
                        st.write(f"**Rows:** {data['row_count']:,}")

                    st.caption("Dataset ID")
                    st.code(st.session_state.dataset_id)

                    st.caption("SQL table name")
                    st.code(st.session_state.activate_dataset_table)

                    st.info(
                        "This dataset will be included in subsequent chat requests."
                    )

            except httpx.HTTPStatusError as exc:
                logger.exception("CSV upload failed")

                try:
                    detail = exc.response.json().get(
                        "detail",
                        "The backend rejected the upload.",
                    )
                except (ValueError, AttributeError):
                    detail = "The backend rejected the upload."

                st.error(
                    f"Upload failed ({exc.response.status_code}): {detail}"
                )

            except httpx.RequestError:
                logger.exception("Could not connect to the backend")
                st.error(
                    "Could not connect to FastAPI. Check that the backend is running."
                )

            except ValueError as exc:
                logger.exception("Invalid upload response")
                st.error(str(exc))

            except Exception:
                logger.exception("Unexpected CSV upload error")
                st.error("An unexpected error occurred during CSV upload.")

    st.divider()
    st.subheader("Active CSV dataset")

    if st.session_state.dataset_id:
        st.success("Dataset selected")

        st.write(f"**File:** {st.session_state.dataset_filename}")

        st.caption("Dataset ID")
        st.code(st.session_state.dataset_id)

        st.caption("SQL table name")
        st.code(st.session_state.activate_dataset_table)

        if st.button("Deactivate dataset", use_container_width=True):
            st.session_state.dataset_id = None
            st.session_state.activate_dataset_table = None
            st.session_state.dataset_filename = None
            st.session_state.pending_mutation = None
            st.rerun()
    else:
        st.info("No dataset selected.")
        st.caption("Upload a CSV file to enable dataset tools.")


# Company Admin management area. All operations are authorized again by FastAPI.
if st.session_state.current_user.get("role") == "admin":
    with st.expander("🏢 Company Admin — MCP & Employee Management", expanded=False):
        st.caption(f"Organization: {st.session_state.current_user.get('organization_id')}")
        mcp_tab, permissions_tab, employees_tab = st.tabs(
            ["MCP Clients", "Dataset Permissions", "Employees"]
        )

        with mcp_tab:
            st.subheader("Create MCP client")
            with st.form("create_mcp_client_form"):
                client_name = st.text_input("Client name", placeholder="reporting-application")
                client_description = st.text_area("Description (optional)")
                create_client_clicked = st.form_submit_button("Create MCP client")
            one_time_key = None
            if create_client_clicked:
                try:
                    created = create_mcp_client(
                        client_name, client_description or None,
                        st.session_state.access_token,
                    )
                    st.success("MCP client created. Copy the API key now; it is shown only in this response.")
                    st.code(created["api_key"], language=None)
                    st.write(f"Client ID: `{created['client_id']}`")
                    st.session_state["company_admin_refresh"] = True
                except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                    detail = exc.response.text if isinstance(exc, httpx.HTTPStatusError) else str(exc)
                    st.error(f"Could not create MCP client: {detail}")

            try:
                client_data = list_mcp_clients(st.session_state.access_token)
                clients = client_data.get("clients", [])
                if clients:
                    st.subheader("Existing MCP clients")
                    for client in clients:
                        with st.container(border=True):
                            col1, col2 = st.columns([3, 1])
                            with col1:
                                st.write(f"**{client['name']}**")
                                st.caption(f"ID: {client['id']} · Last used: {client.get('last_used_at') or 'Never'}")
                            with col2:
                                st.write("Active" if client["is_active"] else "Disabled")
                            action1, action2 = st.columns(2)
                            with action1:
                                if st.button("Rotate API key", key=f"rotate_{client['id']}"):
                                    rotated = rotate_mcp_key(client["id"], st.session_state.access_token)
                                    one_time_key = (client["id"], rotated["api_key"], "rotated")
                            with action2:
                                next_status = not client["is_active"]
                                label = "Disable" if client["is_active"] else "Enable"
                                if st.button(label, key=f"status_{client['id']}"):
                                    set_mcp_client_status(client["id"], next_status, st.session_state.access_token)
                                    st.rerun()
                            if one_time_key and one_time_key[0] == client["id"]:
                                st.warning("New API key — copy it now. The previous key is invalid.")
                                st.code(one_time_key[1], language=None)
                else:
                    st.info("No MCP clients have been created for this organization yet.")
            except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                st.error(f"Could not load MCP clients: {exc}")

        with permissions_tab:
            st.subheader("Grant or revoke dataset access")
            try:
                clients = list_mcp_clients(st.session_state.access_token).get("clients", [])
                datasets = list_org_datasets(st.session_state.access_token).get("datasets", [])
                if not clients or not datasets:
                    st.info("Create an MCP client and upload a dataset to this organization first.")
                else:
                    client_options = {f"{c['name']} ({c['id'][:8]})": c for c in clients}
                    dataset_options = {f"{d['filename']} ({d['id'][:8]})": d for d in datasets}
                    selected_client_label = st.selectbox("MCP client", list(client_options))
                    selected_dataset_label = st.selectbox("Dataset", list(dataset_options))
                    selected_client = client_options[selected_client_label]
                    selected_dataset = dataset_options[selected_dataset_label]
                    existing = next((p for p in selected_client.get("permissions", [])
                                     if p["dataset_id"] == selected_dataset["id"]), None)
                    # One widget per client/dataset pair, so ticks made for one
                    # pair are never saved onto another.
                    pair = f"{selected_client['id']}_{selected_dataset['id']}"
                    can_read = st.checkbox("Read", value=existing["can_read"] if existing else True, key=f"read_{pair}")
                    can_write = st.checkbox("Write", value=existing["can_write"] if existing else False, key=f"write_{pair}")
                    can_approve = st.checkbox("Approve mutations", value=existing["can_approve"] if existing else False, key=f"approve_{pair}")
                    if st.button("Save permissions", type="primary"):
                        set_dataset_permissions(selected_client["id"], selected_dataset["id"],
                            {"can_read": can_read, "can_write": can_write, "can_approve": can_approve},
                            st.session_state.access_token)
                        st.success("Dataset permissions saved.")
                        st.rerun()
                    if existing and st.button("Revoke all access"):
                        revoke_dataset_permissions(selected_client["id"], selected_dataset["id"],
                                                   st.session_state.access_token)
                        st.success("Dataset access revoked.")
                        st.rerun()
            except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                st.error(f"Could not manage dataset permissions: {exc}")

        with employees_tab:
            st.subheader("Create employee account")
            with st.form("create_employee_form"):
                employee_email = st.text_input("Employee email")
                employee_password = st.text_input("Temporary password (minimum 12 characters)", type="password")
                employee_role = st.selectbox("Role", ["user", "admin"])
                create_employee_clicked = st.form_submit_button("Create employee")
            if create_employee_clicked:
                try:
                    create_employee(employee_email, employee_password, employee_role,
                                    st.session_state.access_token)
                    st.success("Employee account created.")
                except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                    detail = exc.response.text if isinstance(exc, httpx.HTTPStatusError) else str(exc)
                    st.error(f"Could not create employee: {detail}")
            try:
                employees = list_employees(st.session_state.access_token).get("employees", [])
                for employee in employees:
                    emp_col, status_col = st.columns([4, 1])
                    with emp_col:
                        st.write(f"**{employee['email']}** · {employee['role']}")
                        st.caption(employee["id"])
                    with status_col:
                        next_active = not employee["is_active"]
                        action_label = "Disable" if employee["is_active"] else "Enable"
                        if st.button(action_label, key=f"employee_status_{employee['id']}"):
                            set_employee_status(employee["id"], next_active,
                                                st.session_state.access_token)
                            st.rerun()
            except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                st.error(f"Could not load employees: {exc}")


for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])


prompt = st.chat_input("Ask me anything...")

if prompt:
    st.session_state.messages.append(
        {
            "role": "user",
            "content": prompt,
        }
    )

    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        with st.spinner("Thinking..."):
            try:
                result = send_message(
                    message=prompt,
                    access_token=st.session_state.access_token,
                    conversation_id=st.session_state.conversation_id,
                    active_dataset_id=st.session_state.dataset_id,
                    active_dataset_table=(
                        st.session_state.activate_dataset_table
                    ),
                )

                if not isinstance(result, dict):
                    raise ValueError("Invalid backend response.")

                reply = result.get("reply")
                conversation_id = result.get("conversation_id")

                if not isinstance(reply, str) or not reply.strip():
                    raise ValueError(
                        "The backend did not return a valid reply."
                    )

                if not conversation_id:
                    raise ValueError(
                        "The backend did not return a conversation ID."
                    )

                st.session_state.conversation_id = str(conversation_id)

                # Only a new preview replaces the current one. A follow-up
                # question must not hide a change that is still pending.
                if result.get("pending_mutations"):
                    st.session_state.pending_mutation = (
                        result["pending_mutations"]
                    )

                st.markdown(reply)

                st.session_state.messages.append(
                    {
                        "role": "assistant",
                        "content": reply,
                    }
                )

            except httpx.HTTPStatusError as exc:
                logger.exception(
                    "Backend returned HTTP %s",
                    exc.response.status_code,
                )

                try:
                    detail = exc.response.json().get(
                        "detail",
                        "The backend returned an error.",
                    )
                except (ValueError, AttributeError):
                    detail = "The backend returned an error."

                st.error(
                    f"Backend error ({exc.response.status_code}): {detail}"
                )

            except httpx.RequestError:
                logger.exception("Could not connect to FastAPI")
                st.error(
                    "Could not connect to the backend. Check that FastAPI is running."
                )

            except (ValueError, KeyError):
                logger.exception("Invalid backend response")
                st.error(
                    "The backend returned an invalid response. "
                    "Check the FastAPI logs and response schema."
                )

            except Exception:
                logger.exception("Unexpected frontend chat error")
                st.error(
                    "An unexpected error occurred. Check the application logs."
                )


pending = st.session_state.pending_mutation
dataset_id = st.session_state.dataset_id

if pending and dataset_id:
    st.divider()
    st.subheader("Review database change")

    pending_id = pending.get("pending_id")

    if not pending_id:
        st.error("The pending mutation is missing its ID.")

    else:
        operation = str(pending.get("operation", "change")).upper()
        matching_rows = pending.get("matching_rows", 0)
        sample_rows = pending.get("sample_rows", [])

        st.warning(
            f"This operation will {operation} data in "
            f"{matching_rows} matching row(s)."
        )

        if sample_rows:
            st.write("Sample of affected rows:")
            st.dataframe(sample_rows, use_container_width=True)

        st.caption(
            "No changes have been made yet. Review the preview before confirming."
        )

        confirm_col, cancel_col = st.columns(2)

        with confirm_col:
            confirm_click = st.button(
                "Confirm Change",
                type="primary",
                use_container_width=True,
                key=f"confirm_{pending_id}",
            )

        with cancel_col:
            cancel_click = st.button(
                "Cancel Change",
                use_container_width=True,
                key=f"cancel_{pending_id}",
            )

        if confirm_click:
            try:
                with st.spinner("Applying database change..."):
                    result = confirm_mutation(
                        pending_id=str(pending_id),
                        dataset_id=dataset_id,
                        confirmation_token=str(
                            pending.get("confirmation_token") or ""
                        ),
                        access_token=st.session_state.access_token,
                    )

                if result.get("success"):
                    st.session_state.pending_mutation = None

                    rows_affected = result.get("rows_affected", 0)
                    st.success(
                        f"Changes applied successfully. Rows affected: {rows_affected}"
                    )
                    st.rerun()
                else:
                    st.error(
                        result.get(
                            "error",
                            "The backend did not confirm the change.",
                        )
                    )

            except httpx.HTTPStatusError as exc:
                try:
                    detail = exc.response.json().get(
                        "detail",
                        "The backend rejected the confirmation.",
                    )
                except (ValueError, AttributeError):
                    detail = "The backend rejected the confirmation."

                st.error(f"Confirmation failed: {detail}")
                # 400 means this preview can no longer be used (expired,
                # cancelled, or data changed), so do not keep showing it.
                if exc.response.status_code == 400:
                    st.session_state.pending_mutation = None

            except httpx.RequestError:
                logger.exception("Mutation confirmation request failed")
                st.error(
                    "Could not connect to FastAPI. Check that the backend is running."
                )

            except Exception:
                logger.exception("Unexpected mutation confirmation error")
                st.error("An unexpected error occurred during confirmation.")

        if cancel_click:
            try:
                result = cancel_mutation(
                    pending_id=str(pending_id),
                    dataset_id=dataset_id,
                    access_token=st.session_state.access_token,
                )

                if result.get("success") and result.get("cancelled"):
                    st.session_state.pending_mutation = None
                    st.success(
                        "Pending change cancelled. No changes were made."
                    )
                    st.rerun()
                else:
                    st.error(
                        result.get(
                            "error",
                            "The backend did not confirm the cancellation.",
                        )
                    )

            except httpx.HTTPStatusError as exc:
                try:
                    detail = exc.response.json().get(
                        "detail",
                        "The backend rejected the cancellation.",
                    )
                except (ValueError, AttributeError):
                    detail = "The backend rejected the cancellation."

                st.error(f"Cancellation failed: {detail}")
                # 400 means this preview can no longer be used (expired,
                # cancelled, or data changed), so do not keep showing it.
                if exc.response.status_code == 400:
                    st.session_state.pending_mutation = None

            except httpx.RequestError:
                logger.exception("Mutation cancellation request failed")
                st.error(
                    "Could not connect to FastAPI. Check that the backend is running."
                )

            except Exception:
                logger.exception("Unexpected mutation cancellation error")
                st.error("An unexpected error occurred during cancellation.")
