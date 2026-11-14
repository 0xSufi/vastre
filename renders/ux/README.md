# Auth UX fix

Clicking Rent used to fail with a raw `missing bearer token`. Three causes:

1. Offer search is a **public** endpoint, so the page rendered fine with no key
   and looked signed in — until the first action failed.
2. There was **no way to create an account from the UI at all**; you had to mint
   a key with `curl`.
3. Backend auth errors were surfaced verbatim, which is accurate but useless.

| File | Shows |
|---|---|
| `signed-out.png` | Banner + "not signed in", with public search still working |
| `key-page.png` | Create-an-account form, existing-key field, sign out |
| `signed-in.png` | Instances after creating an account and renting through the UI |
