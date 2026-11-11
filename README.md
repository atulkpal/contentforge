# ContentForge PC V1.4 – Instagram Recovery Build

This build keeps the V1.3/V1.4 local SQLite library and downloads structure. It adds safer Instagram diagnostics, optional local Netscape-format `cookies.txt` support, and a multi-URL workflow for individual Reels/posts.

## Important status
The supplied diagnostic log shows gallery-dl 1.32.19 raising `KeyError: PolarisProfilePageContentQuery` during profile extraction. This is an upstream Instagram extractor compatibility failure. This build does **not** claim to repair Instagram's changing profile GraphQL endpoint. It reports that specific failure clearly and provides a practical individual-link catalogue path while profile extraction is unavailable.

## Install
1. Stop Streamlit with Ctrl+C.
2. Back up your current project folder.
3. Extract this ZIP and copy the Python files and `requirements.txt` over your existing project.
4. Do not delete `data/` or `downloads/`; the existing database and media are preserved.
5. Run `pip install -U -r requirements.txt`.
6. Start with `streamlit run app.py`.

## Instagram authentication
- Preferred first attempt: fully exit Chrome (including background processes), then enable the Chrome session checkbox.
- Alternative: export a Netscape-format Instagram `cookies.txt` file using a trusted browser extension, keep it private, and enter its local path in the app. ContentForge does not upload it.
- Never share the cookies file. Delete it when no longer needed.

## Workaround for profile extractor failure
Open the Instagram profile in Chrome, copy accessible Reel/post URLs, paste one URL per line into **Paste one Reel/post URL per line**, and click **Catalogue pasted Instagram links**. These individual URLs are processed independently, so one inaccessible item does not stop the rest.

## Storage
`downloads/Instagram/<creator>/` and `downloads/<Platform>/<Creator>/`.

Only acquire and republish content you are authorized to use. Private content and platform access controls are not bypassed.
