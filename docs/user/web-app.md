# Web app

A mobile-first web interface over your budget database. It shows your balance, monthly
review, operations ledger, trends, and connection status, and lets you categorize
operations, link them to budgets or planned operations, and manage budgets and planned
operations. Every interaction stays on the page or opens a dedicated page — there are no
blocking pop-up dialogs. To run it as a background service reachable from your phone and
other PCs over Tailscale, see the [deployment guide](deployment.md).

## Running the app

The app is served by uvicorn as a factory:

```bash
uvicorn --factory budget_forecaster.web.app:create_app
```

By default it reads `config.yaml` from the working directory. Point it at another config
with an environment variable:

```bash
BUDGET_CONFIG=~/.config/budget-forecaster/config.yaml uvicorn --factory budget_forecaster.web.app:create_app
```

The app binds to `127.0.0.1:8000` by default. Open <http://127.0.0.1:8000> and sign in
with the shared password.

## Authentication

Access is gated by a single shared password, so you and anyone you share it with reach
the same household budget. The password never leaves the server: each device just opens
the URL, lands on the login page, and types the password. There is nothing to install or
configure on the phones and PCs that connect.

The server needs two secrets: a signing key for the session cookie and the password
hash.

Generate the password hash once (prompts for the password, keeps it off your shell
history):

```bash
python -m budget_forecaster.main hash-password
```

Provide both secrets through the environment (recommended for a deployed server):

```bash
export BUDGET_WEB_SECRET_KEY="a-long-random-string"
export BUDGET_WEB_PASSWORD_HASH="pbkdf2_sha256$480000$...."
```

For local development you can instead put them in a `web:` section of the config file
(see Configuration). The environment always wins over the config file. The app refuses
to start if neither source provides both secrets.

## Sections

| Section    | What it shows                                                                                                |
| ---------- | ------------------------------------------------------------------------------------------------------------ |
| Accueil    | Available margin, balance, what is left to categorize, overdue payments, this month, upcoming                |
| Mois       | Per-category planned vs actual for one month; switch months from the URL or the arrows                       |
| Budgets    | All budgets and planned operations, whatever month they fall in; create, edit, split, delete                 |
| Opérations | The full ledger, searchable; **Filtrer** adds category, dates, "uncategorized", "to review" and "not linked" |
| Tendances  | Balance evolution over time, gaps to plan of past months, and expense breakdown by category                  |
| Réglages   | Bank connection and sync history, manual import, categories, backups, the margin threshold, the theme        |

Navigation is a bottom bar on phones and a left sidebar on wider screens, each tab with
an icon.

Wherever a figure needs a word of explanation, an ⓘ sits next to it: tap or hover it and
the explanation appears. It works the same on a phone as on a desktop — nothing is
explained by hovering alone. In Mois, where the column headers do not fit on a phone,
**Ce que veulent dire les colonnes** under the table opens the same definitions.

Accueil opens on a summary band: the **available margin** as the one figure to read
first, coloured green / amber / red against your safety threshold, with your balance and
the number of operations left to categorize beside it. Réglages lets you edit that
threshold, and holds the log-out action (reachable on mobile, where there is no
sidebar).

Every part of Accueil keeps its place whether or not it has something to say. With
nothing left to categorize the tile shows a quiet zero; with every planned payment
settled the overdue card says so instead of disappearing; with no forecast yet the
margin points you at Budgets. So the page reads the same from one visit to the next, and
you find things where you left them.

The Accueil upcoming list covers what is still ahead of your balance date. A planned
payment nothing matched by then is **overdue** instead, and appears in its own card
above the list, with a count on the Accueil tab so you see it from any page.

Each overdue row says how late the payment is and whether the forecast still counts it:
for a month it does, on the day after your balance date, then it stops being counted and
the row says so. It stays listed a second month, which is there for you to notice it,
and then the row leaves the card, taking its two decisions with it — by that point the
amount has been out of the forecast for a month, so there is nothing left to settle. A
decision you took while the row was there is kept for good, so a postponement made in
time still moves the amount long after. Linking the payment stays possible whenever you
find it, from the operation's own row in Opérations.

A row shows only what it takes to recognize the payment: its name, how late it is, and
its amount. Tapping it unfolds the issues that occurrence can take, so a card holding
three of them stays a list rather than a wall of buttons. Cancelling a date or undoing a
decision leaves the row open, since another decision is usually coming.

**Modifier**, among those issues, opens the planned operation itself, for when the
payment keeps arriving late or off-amount and the recurrence is what needs fixing. It
edits the whole series, not the occurrence in front of you — for a single date,
**Reporter** is the tool, and the edit page can split the recurrence from a date. Names
in the Accueil upcoming list open the same page.

**Lier…** is the first thing to try. Most often the payment did happen and the matcher
did not recognize it, so the page lists the operations that could be it, best first,
ranked by the same score the automatic matching uses. Each one shows its date, that
score and a hint such as "même montant". A search box reaches operations well outside
the dates around the occurrence, for when you remember the label or the note but not the
day, and weak matches stay behind a **Tout afficher** toggle. When nothing comes close
the list says so rather than filling up with near-misses.

An operation another budget or planned payment already counts is offered too — the
matcher giving a payment to the wrong target is exactly the mistake this page exists to
fix. It carries a note saying what counts it today, and asks before it moves: the
confirmation tells you what the previous target gets back, whether that means an
occurrence going back overdue, one returning to the upcoming list, or a budget simply no
longer counting the operation. Every candidate asks before it links, since undoing means
finding the operation in Opérations and using **Délier**.

When no operation is the payment, the same page offers the two decisions. **Reporter**
moves the payment to a date you pick, offered as the next occurrence or tomorrow before
you type anything; the forecast then counts it there, and the upcoming list shows it on
its new date with where it came from. **Oublier** declares that the payment never
happened; the confirmation tells you how much comes back to your margin first. Both are
on the overdue row as well, and the margin at the top of Accueil updates with your
decision. **Rétablir** undoes it — right away on the row, or later from the planned
operation's **Occurrences**, which lists every occurrence you decided about. Linking the
payment afterwards drops the decision from that list: the operation settles the
occurrence, so there is nothing left to undo. A payment made in cash has no operation to
link, so forgetting it is the answer there.

Both decisions land on the occurrence in front of you, never on the series: the next
month comes back on its own date whatever you decided about this one. **Modifier
l'opération planifiée** is the one that reaches the recurrence.

When a sync has failed the card and the page withhold both decisions and say so:
operations are probably missing, and forgetting a payment that did happen would be worse
than waiting. Linking stays available, since an operation already imported is there
whatever the sync left out — the page warns that what you are looking for may be among
the missing. Editing the series stays available too, for the same reason: a wrong
recurrence is wrong whatever the sync brought back.

On Tendances, **Écarts au prévu** compares the last 3, 6 or 12 months that are over with
the plan. The current month is left out, and so is any month before the first one the
account covers in full. The headline gives how far below or above the plan a month ended
on average. Under it, the gap splits into five causes: budgets overspent or left
unspent, planned payments made at another amount, planned payments never made, unplanned
spending and unplanned income. The causes add up to what the Mois view shows month by
month. Tap a cause to list only its gaps below, and tap it again to see every cause.

**Ce qui pèse le plus** lists the budgets, planned payments and categories behind the
largest gaps, all causes mixed, each with a line such as "470 EUR dépensés en moyenne
pour 400 EUR prévus, dépassé 6 mois sur 6". A budget or a planned payment opens its
**Occurrences**, which lists its operations and links to its form. An unplanned category
opens Opérations filtered on that category, those months and unlinked operations.
**Retour** at the top of that list goes back to the card, also from an operation opened
there. **Tout voir** lists every gap, and each bar of **Écart de chaque mois** opens
that month in Mois. The plan is the current one: a budget edited in place rewrites its
own past gaps, while a split keeps them.

A button under a row corrects the plan when the fix is clear. A row whose gap is under 5
EUR a month gets no button.

| Button                       | Shown when                                                |
| ---------------------------- | --------------------------------------------------------- |
| Passer le budget à X         | the budget was off the same way at least one month in two |
| Passer le montant prévu à X  | the latest payment differs from the planned amount        |
| Ne plus prévoir              | the last two occurrences were never paid                  |
| Créer un budget mensuel de X | an unplanned category came back at least one month in two |

The first three buttons ask for confirmation on the card before they change anything. A
new amount goes through a split, from the first occurrence of the current month or
later, so past months keep their plan. **Ajuster…** opens the same split on the edit
page, to change its values first. The last button opens the new budget form, filled in.

The expense breakdown donut folds small categories into a single grey **Other
categories** slice. A slider below the donut sets the cutoff: any category below that
share of the period total is folded in, and the donut re-renders live as you drag. Set
it to 0% to show every category separately. The folded categories and their amounts are
listed under the Other slice in the legend. The setting is remembered across visits.

## Categorizing operations

In Opérations, each row carries a category dropdown: change it and the row updates on
the spot. The "N to categorize" badge on the Operations tab counts what is still
uncategorized and drops as you go.

Imported operations often arrive already categorized. After each import or sync, the app
guesses a category for every uncategorized operation, from the first of these that
applies:

1. The category of the planned operation or budget you linked the payment to.
2. The category of the planned operation the payment matches.
3. The category you gave the same payee the last few times, if you always gave the same
   one.
4. A built-in list of common payees, such as supermarket chains or the SNCF.

An operation you set back to uncategorized yourself is left alone, and a category you
chose is never replaced.

An automatic category reads "(auto)" in the dropdown, such as "Courses (auto)", with a ✓
button beside it that validates it. Picking the plain "Courses" entry of the list
validates it too, and picking another category replaces it. Either way the category
becomes yours. Tick "À revoir" behind **Filtrer** to list only the automatic categories
you have not validated yet.

An operation left uncategorized can offer a "Suggestion" button under its dropdown. It
proposes the category you gave most often among the last five operations of the same
payee, and applies it in one click.

An operation's own page carries the same dropdown, on the Catégorie line. It is where
you have the date, the amount and the link in front of you, so the category can be fixed
there rather than by finding the row again in the ledger.

On the Note line below it, you can write a few words of your own for a payment whose
bank label is meaningless, such as a cheque that shows only its number. The note is
saved when you leave the field or press Enter, and emptying the field removes it. The
ledger shows the note in grey under the description, and its search box finds an
operation by its note as well. The note stays when a later sync replaces a file
operation with its copy from the bank.

To categorize several at once, tick the rows you want. A bar appears at the bottom with
a category picker; choose one and apply it to the whole selection. It starts on
"Choisissez une catégorie…", and "Catégoriser" stays out of reach until you pick one, so
the selection never takes a category you did not name. When the selection holds
automatic categories, a "Valider" button validates them all at once. On a phone the
picker and "Catégoriser" share the first line, with the count, "Valider" and "Effacer"
below it. While rows are selected you always categorize one way at a time: the per-row
dropdowns step aside, disabled on a wide screen and replaced on a phone by the category
in plain grey text, so you keep seeing which rows are already sorted while you choose.
Clear the selection to go back to per-row editing.

## Linking an operation

Open an operation, then "Lier…". A search box narrows the candidates, and weak matches
stay behind a "show all" toggle so the list is short by default. The link page lists
candidate targets ranked by how well they match, each with its match score and a hint
such as "même montant". Pick a target and its dated occurrences appear below; the best
match is preselected. Step the window with the arrows when the occurrence you want is
further out. Confirm to create the link, or use "Délier" on an already-linked operation
to remove it. Either way, you land back on the operation.

## Forecasting a payment you just saw

A recurring payment showing up in the ledger for the first time can become a planned
operation without retyping it. Open the operation, then **Prévoir**: the form arrives
filled from the payment — amount, category, its own date as the start date, monthly
recurrence — and named after the one word of the bank label that says who was paid, with
the raw label kept underneath so you can rename it. "Reconnaître par" holds that same
word as the keyword future payments must contain; trim it to what will come back every
month, since a reference number or a month never will.

Saving links the payment to the first occurrence, so it counts straight away. An
operation already linked to something else keeps that link. You land back on the
operation, where the "Lien" line names whatever counts it.

When an existing planned operation already fits the payment, a note above the form names
it and offers to link to it instead — worth taking, since a second entry for the same
payment would be forecast twice every month. Starting from an old payment also warns
you: the occurrences since that date are expected too, and those with no matching
operation show up as overdue on Accueil.

## Budgets and planned operations

The month drill-down and the Budgets tab both edit the same items.

- **In context**: in Mois, tap a category to expand its budgets, planned operations, and
  the operations attributed to them. Tap any of them to edit it.
- **All of them**: the Budgets tab lists every budget and planned operation, whatever
  month they fall in — the place to reach items that don't appear in the current month
  (an annual budget, say). Budgets and planned operations sit under their own sub-tabs;
  each list has a search box and an **Ajouter** button. **Filtrer** opens the category
  filter and "Actifs seulement", ticked by default (untick it to see expired items). The
  number on **Filtrer** counts the filters changed from their default.

Editing opens on its own page with a working back button. From there you set the amount,
category, dates, and recurrence. One row of buttons closes the page: **Supprimer**,
**Terminer**, **Scinder**, **Occurrences** and **Enregistrer**. Supprimer and Terminer
ask for a confirmation in place of the row first. Saving returns you to wherever you
came from.

**Terminer**, on a recurring item that is still running, sets its end date to today.
Past occurrences and their links stay, and later occurrences leave the forecast. For a
budget, the current period leaves the forecast too, although it has already started. The
ended item then drops out of the "active only" list. To end an item on another date,
fill **End date** instead.

**Montant selon le mois**, on an item that recurs every month, gives each calendar month
its own amount, repeated every year. An empty month keeps the amount at the top of the
form, and 0 means nothing that month: the canteen in July and August, or the month an
electricity payment plan skips. A planned operation's month can have the other sign,
such as the estimated refund of a yearly regularization; once the real amount is known,
set it with **Montant…** on that year's occurrence. A budget's month keeps the sign of
the budget. The months are dropped when the item stops recurring monthly.

**Occurrences** opens a page of its own. **À venir** lists the next twelve occurrences,
or periods for a budget, with their amount. **Passées** lists the operations the item
counted over the last six months, newest first. **Voir plus** goes back six more months.
For a planned operation, each occurrence shows the operation that paid it, or says how
many days late it is, or that it was never linked, postponed or forgotten. A paid
occurrence reads "comme prévu", or shows the amount paid against the amount planned. A
late or unlinked occurrence has a **Lier…** button to the same picker as the Accueil
card. For a budget, each period shows what it spent against the budget amount. Tap a
period to list its operations; only the running one starts open. **Chercher les
opérations non liées** opens Opérations on the budget's category, that period and its
unlinked operations. Each operation opens its own page. For a planned operation,
**Échéances traitées** follows, with the postponed and forgotten occurrences and their
**Rétablir**. **Modifier** goes back to the form.

**Montant…**, under each occurrence of a recurring item, sets the amount of that
occurrence only. Type it the way you write it, such as "1 000,50" or "-950". The
occurrence then shows its amount, with the usual one under it, and the forecast and the
margin count it. A zero amount reads "Rien ce mois-ci" on a monthly item, "Rien de
prévu" on any other: the occurrence is not expected, and it is never late. **Rétablir**
brings the usual amount back, which is the month's amount when the item has one. A
budget period keeps the sign of the budget. On Accueil, each upcoming payment opens its
row on this page.

Splitting a recurring item from a chosen date is a separate submission: tap **Scinder**,
give the date and the new values, then confirm with the **Scinder** button under them.
The other buttons hide while that section is open, and tapping **Scinder** at the top
closes it. The original segment stops the day before the split and keeps its history;
the new one runs from the split date onward, so both appear in the list.

## Linking a bank

When Enable Banking is configured but no bank is linked yet, Réglages shows a **Link a
bank** button. It opens a page listing the banks in your country, with a filter box;
pick yours and continue. You're sent to your bank to sign in and authorize access, then
brought back automatically, and a confirmation appears on Réglages. Your bank password
stays with your bank.

Once a bank is linked, the same page offers **Renew** to re-authorize before the consent
expires — the expiry banner links straight to it. The
[Enable Banking guide](enable-banking.md) covers the portal setup and the `redirect_url`
the callback needs.

## Consent banner

When a bank connection is configured and its consent is expiring (within 14 days) or
already expired, a banner appears on every page with a link to renew it. No banner shows
when the connection is valid or when Enable Banking is not configured.

## Sync history and failures

Your data refreshes on its own: the app syncs once a day while it runs, and right away
at startup when the last sync is a day old. The Sync card in Réglages lists the recent
runs — when each ran, its source (Bank or Swile), whether it succeeded, how many
operations were new or duplicates, and the resulting balance (or the error, for a failed
run). Because that sync runs unattended, a failure would otherwise go unnoticed: when
the most recent run failed, a red banner appears on every page pointing to Réglages. A
failed sync is not retried before the next day; press "Sync now" once the cause is
fixed.

The banner clears once a later sync succeeds. It also stays silent for a failure that
predates your current bank authorization — if a sync failed because the consent had
expired and you have since renewed it, that old failure is treated as resolved and no
banner shows. A failure that happened under the current authorization (a bank outage,
say) still raises the banner.

A single "Sync now" button in the Sync card syncs every connected source at once (the
bank and Swile), without waiting for the next scheduled run. Each source records its own
run. A source you have not connected is skipped, and one source failing does not stop
the others. The button is hidden when nothing is connected yet.

## Swile sync

Swile syncs alongside the bank, through the same "Sync now" button and the same daily
sync. See the [Swile sync guide](swile-sync.md) for the one-time enrollment.

## Manual file import

Manual import stays available as a fallback (for example if a Swile reconnect is due).
The Imports section of Réglages takes a bank export directly: pick a BNP `.xls` or a
Swile `.zip` and press Import. The file goes through the same import as the automatic
sync, so operations are deduplicated and categorized the same way.

The result appears right below the button: the account, its balance date, and how many
operations were new or skipped as duplicates. An unsupported file is refused with a
message and nothing is imported.

Keep the Swile export under its original name. The `.zip` is recognized by its
`swile-export-YYYY-MM-DD.zip` name, so a renamed file is not accepted.

## Categories

Réglages opens a **Catégories** page that lists every category with the number of
operations filed under it. Type a name at the top and press **Ajouter** to create one:
it joins every category list straight away.

Open a category to rename it or delete it. A rename changes the name everywhere, and the
operations keep their category. **Supprimer…** asks which category takes over what was
filed under the deleted one, and says how many operations, planned operations and
budgets will move. It proposes **Non catégorisé** by default.

**Non catégorisé** can be neither renamed nor deleted, because imported operations start
there and the automatic categorization only looks at them. A built-in category you never
renamed follows the language of the app. A category you created or renamed shows the
name you typed. Deleting a category that a built-in keyword rule points to turns that
rule off, so the payee's next operations stay uncategorized.

## Theme

Réglages holds a Theme switcher: **Auto**, **Clair**, **Sombre**. Auto follows what your
phone or computer is set to, including a change made while the app stays open. Picking
Clair or Sombre overrides it and repaints straight away, with no reload.

The choice is stored in the browser, so it is per device and per browser: your phone can
be dark while the desktop stays light, and the other users of the budget keep their own.
Everything else in Réglages is shared.
