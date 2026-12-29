# thesis-api

[Reproduce the thesis results](evaluation/README.md)

The workspace backend uses this private FastAPI service to call GitHub, Jira and Google Calendar. Each request uses one signed-in user's OAuth token and selected resource. There are no shared provider accounts, anonymous reads or unprefixed provider routes.

## Local development

Use Python 3.12 and a virtual environment. From this directory run

```sh
python -m pip install -r requirements.txt
python -B -m unittest discover -s tests -v
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Tests use synthetic service credentials and mock the provider network. The unauthenticated [health check](http://127.0.0.1:8000/healthz) returns plain `ok` even when service credentials are missing. It checks process availability only.

For local integration testing set `API_BASIC_USER` and `API_BASIC_PASS` in the process environment or an ignored local `.env` file using the keys in `.env.example`. Use a dedicated test service identity. Keep provider credentials out of this service's settings, images and logs.

You can also run `docker compose up --build` for local testing. The local HTTP listener is published on loopback only. Kubernetes overrides the image command to run Uvicorn with mutual TLS. Keep the API private and require the workspace client's certificate in addition to Basic authentication. For deployment, mount the certificate, key and client CA so UID 10001 can read them.

## Request contract

The trusted workspace server authenticates the user, resolves the active connection and obtains approval for writes before calling this API. Each provider call is a JSON POST with exactly one of each of the following headers.

- `Authorization` carries HTTP Basic service credentials.
- `X-Provider-Token` carries the user's OAuth access token without a scheme.
- `X-Provider-Target` carries padded URL-safe Base64 of a UTF-8 JSON object with the exact fields listed below. The workspace server obtains these values from the user's saved selection.

| Route prefix | POST actions under that prefix | Target fields |
| --- | --- | --- |
| `/personal/github/` | `pulls:list`, `pulls:get`, `pulls/comments:create` | `owner`, `installation_id` |
| `/personal/jira/` | `issues:search`, `issues:create`, `issues/comments:list`, `issues/comments:add` | `cloud_id`, `project` |
| `/personal/gcal/` | `events:list`, `events:create` | `calendar_id` |

GitHub targets contain the account login and a positive decimal installation ID encoded as a string. Every GitHub body supplies the matching `owner`. Omit `repo` on `pulls:list` to search across the installation, or pass one repository basename to narrow the results. Lists default to open pull requests ordered by most recently updated. Each row includes its `repo`. Both `pulls:get` and `pulls/comments:create` require a repository and a positive `pull_number`. A comment is submitted only after GitHub confirms the matching pull request.

On each call the service checks the [installation's accessible repositories](https://docs.github.com/en/rest/apps/installations#list-repositories-accessible-to-the-user-access-token) using the user's grant. Account-wide reads use GitHub's [user or organization search](https://docs.github.com/en/search-github/searching-on-github/searching-issues-and-pull-requests#search-within-a-users-or-organizations-repositories) and filter results against that membership before paginating. Incomplete responses fail closed. Narrow the request to a repository when the account search times out or exceeds the [1,000-result search window](https://docs.github.com/en/rest/search/search#about-search).

For open PRs, an optional `pull_filter` selects one [GitHub search qualifier](https://docs.github.com/en/search-github/searching-on-github/searching-issues-and-pull-requests#search-by-pull-request-review-status-and-reviewer). Use `required` for `review:required`, `unreviewed` for `review:none`, `requested` for `user-review-requested:@me`, `authored` for `author:@me` or `assigned` for `assignee:@me`. GitHub resolves `@me` with the selected user token. A direct review request excludes requests addressed only to a team. For a single repository, the service verifies membership before searching and checks the repository again on returned rows.

An unfiltered request still returns a list in `upstream`. A successful filtered request returns an object such as `{"pull_filter":"required","pulls":[]}` there, even on an empty page. Clients must check the matching filter before displaying the list. This prevents a rollback to an older API from silently dropping a requested filter.

Calendar bodies must supply the matching `calendarId`. Jira builds its own project-scoped query and verifies the current issue key and project before reading or adding comments.

To summarise a single Jira issue, send only `{"issue_id":"ABC-32"}` to `/personal/jira/issues:search`. The API uses the signed-in user's [Get issue](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issues/#api-rest-api-3-issue-issueidorkey-get) request and checks the current key and project, including when Jira resolves an old alias. A moved or renamed issue cannot satisfy the request. A successful response includes `upstream.issue_id`, a total of one and one entry in `upstream.issues` containing the key, summary and status. Clients must verify the acknowledgement and returned key before displaying or generating an answer. Omit `issue_id` for the regular search path.

Successful responses contain filtered `upstream` data and `meta` with timing and status. Missing service configuration returns 503. Bad service credentials return 401 with a Basic challenge. A provider 401 has no Basic challenge so the workspace can prompt for reconnection. Missing or invalid personal context returns 400 and a resource mismatch returns 403. The service never follows provider redirects or retries a failed write. Check the provider before resubmitting an action after a timeout.

### Jira dates and comment order

Issue search interprets both date limits as inclusive calendar days in Jira's time zone. Equal limits select one day. The upper JQL limit is midnight on the following day. The comments endpoint accepts `created ASC` and `created DESC` or their Jira equivalents `created` and `-created`. Project membership is checked before requesting comments.

See [Jira date fields](https://support.atlassian.com/jira-software-cloud/docs/jql-fields/) and [the comments API](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issue-comments/).

For personal task reads, the boolean `assigned_to_me` adds [Jira's currentUser()](https://support.atlassian.com/jira-software-cloud/docs/jql-functions/) to the project-scoped query. The caller cannot select a user name through this filter. The API acknowledges the filter on the result page so the bridge can reject a response from an earlier API.
