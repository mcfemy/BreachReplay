# Phase 5 Acceptance — Production Walk

Checklist for the four acceptance criteria in
`docs/BREACHREPLAY_GAME_OVERHAUL_SPEC.md` §7, run against
**https://breachreplay.com** after the 2026-12-25 deploys (PRs #66–#69,
#71–#76). Tick each box only after seeing it work. Note anything off in
the **Findings** section at the bottom, with the page and what you saw.

**Before you start**

- A fresh private/incognito window for the new-user walk (no cookies, no
  saved login).
- A phone, or Chrome DevTools device mode, for the mobile checks.
- A new email address you have never registered with (a `+phase5` alias
  works).
- For the enterprise checks: an owner/admin account in an org, your SAML
  identity provider's test app, a webhook catcher URL (for example a
  webhook.site URL), and Stripe in test mode.

Time needed: about 45 minutes for A–C, plus D if you re-verify everything.

---

## A. Banned-word grep — already PASS

Done 2026-12-25 on `main`: hits only on enterprise, legal, certificate and
admin surfaces. Re-run only if copy changed since:

```bash
grep -rniE "\b(training|curriculum|learning objectives?|module|assessment|competency|courseware|tabletop)\b" frontend/src --include=*.tsx | grep -v test
```

- [x] Every hit is on an enterprise, certificate, legal or admin page.

---

## B. A new user's first 15 minutes

Watch every screen for academic words: *training, curriculum, learning
objectives, module, assessment, competency, courseware, tabletop*. One hit
anywhere in this walk is a FAIL; write down where.

**1. Teaser (logged out, incognito)**
- [ ] Open `https://breachreplay.com/`. The alert feed starts typing within
      about 3 seconds.
- [ ] Play the teaser to the end without signing up. No login wall, no
      cookie wall. It ends within 90 seconds.
- [ ] Each action changes the network map right away.
- [ ] Scroll below the teaser: the case-file cards (Colonial, MGM, NHS,
      SolarWinds) and a "For security teams" band show.
- [ ] The nav shows **For teams** (not "Pricing") and it opens `/enterprise`.

**2. Sign up from the teaser result**
- [ ] Use the sign-up prompt on the teaser result and register with the new
      email.
- [ ] You land in the Daily Breach or the scenario library, not a blank
      dashboard.
- [ ] The **Teaser Survivor** achievement is visible (toast or profile).
- [ ] The sidebar shows **Team play → Bring your team**, not Teams or Org
      Upload (a new account has no org).

**3. Daily Breach**
- [ ] Open **Daily** (`/daily`) and play today's breach.
- [ ] The run ends within 8 minutes.
- [ ] The result screen shows the outcome, your rank, and the **One more
      run?** box with "Run another case file" and the next-Daily countdown.
- [ ] **Reload the page.** You still see your result, not the lobby and not
      a "RESPOND NOW" button. (Fixed in #71.)
- [ ] Try to play again: you get the result, not a second run.

**4. Share**
- [ ] Use the share button on the Daily result.
- [ ] Paste the emoji grid into WhatsApp or Slack: it lines up cleanly.
- [ ] Open the share link in a different, logged-out browser: the public run
      page loads with no login.

**5. Scenario library and a case file**
- [ ] `/scenarios` shows case files with real-world stakes on the cards and
      "10-minute run". There is no full-length option (consumer runs are
      compressed only).
- [ ] Start one case file. When it ends, the footer shows **One more run?**
      instead of a plain back button.

**6. Daily Drill (if reachable from the dashboard)**
- [ ] Answer a question and press **Next**: you get a different question,
      not the same one again. (Fixed in #71.)

---

## C. Enterprise flows unchanged

Use the owner/admin account of an org. SAML and SIEM have no settings page;
they are configured through the API with your login token. Get the token
from DevTools → Application → Local Storage → `br_token` after logging in,
then in PowerShell set `$T = "<token>"`. Don't paste the token anywhere
else; it is a live login.

**1. Enterprise entry points**
- [ ] `/enterprise` loads with the team/compliance pitch (tabletop, NIST,
      SAML), and has a **Play a breach** link back to `/`.
- [ ] `/classic` redirects to `/enterprise`.
- [ ] `/pricing` and `/security` load.
- [ ] Logged in as an org member, the sidebar shows **Organization → Teams,
      Org Upload**.

**2. SAML login**
- [ ] Check the config is in place:
      `Invoke-RestMethod https://breachreplay.com/api/v1/auth/saml/config -Headers @{Authorization="Bearer $T"}`
- [ ] Log out. On `/login`, use **Enterprise SSO**, enter the org's email
      domain, sign in at your identity provider.
- [ ] You come back logged in to BreachReplay as that user, in the org.

**3. Org tabletop**
- [ ] From **Teams**, start an org session on any scenario.
- [ ] A second account in the org joins from the lobby.
- [ ] Play through to the debrief (`/session/<id>/debrief`): both players
      see it, and the decision-gate flow works as before.

**4. SIEM webhook**
- [ ] Point SIEM at your webhook catcher:
      `Invoke-RestMethod -Method Post https://breachreplay.com/api/v1/siem/configure -Headers @{Authorization="Bearer $T"} -ContentType "application/json" -Body '{"format":"generic","webhook_url":"https://webhook.site/<your-id>"}'`
- [ ] Send a test event:
      `Invoke-RestMethod -Method Post https://breachreplay.com/api/v1/siem/test -Headers @{Authorization="Bearer $T"}`
- [ ] The event arrives at the catcher.
- [ ] Optional: run an org session and confirm decision events arrive too.
- [ ] Afterwards, point SIEM back at the org's real endpoint (or remove the
      test URL) so test traffic doesn't keep going to the catcher.

**5. Stripe checkout**
- [ ] On `/pricing`, start checkout for a paid plan. The Stripe checkout
      page loads with the right plan and price.
- [ ] In test mode, pay with card `4242 4242 4242 4242`. You return to the
      site and the plan shows as active.
- [ ] If you only have live keys, stop at the checkout page loading; do not
      pay.
- [ ] Billing portal (manage subscription) opens from settings.

---

## D. Phase 1–4 checklists on production

The spec asks for all earlier checklists to be re-verified. Most items are
covered by B and C above or by the CI test suite (determinism, leak safety,
escalate-once). These are the ones only a person can check:

**Phase 1 — teaser**
- [ ] Lighthouse (Chrome DevTools → Lighthouse → Mobile) on `/`:
      performance 85 or higher.
- [ ] Teaser plays on mobile Safari and on Chrome.

**Phase 2 — action console**
- [ ] Doing nothing in the Daily loses within 8 minutes, with a debrief that
      makes sense.
- [ ] The whole loop is playable one-thumbed on a phone.
- [ ] `escalate` works once and freezes the clock; a second escalate is
      refused.

**Phase 3 — feel and sharing**
- [ ] With "reduce motion" turned on in the OS, typing effects, pulses and
      shake stop, and everything is still usable.
- [ ] The sound toggle survives a reload, and no sound plays before your
      first tap.
- [ ] Share cards look right for a win, a loss, and a partial result.

**Phase 4 — ghost racing**
- [ ] On mobile, the race shows the two maps stacked, not side by side.
- [ ] From a shared run link, a brand-new account can sign up and race it.
- [ ] Beating someone's run sends them one email, and the unsubscribe link
      stops further emails.

---

## Sign-off

| Section | Result | Date | Notes |
|---|---|---|---|
| A. Banned-word grep | PASS | 2026-12-25 | |
| B. First 15 minutes | | | |
| C. Enterprise flows | | | |
| D. Phase 1–4 re-check | | | |

## Findings

Write each problem as: page or step, what you expected, what you saw.

-
