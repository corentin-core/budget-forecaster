# Planned Operations & Budgets

This document describes the management of planned operations and budgets, including
modification operations like splitting.

## Overview

PlannedOperation and Budget extend ForecastOperationRange and represent expected future
activity. Both include an OperationMatcher for automatic linking to historic operations.

For the operation hierarchy and linking system basics, see
[Operations & Linking](operations.md).

## Splitting Operations and Budgets

Split functionality allows users to modify recurring planned operations or budgets from
a specific date while preserving historical data.

### Split Process

```mermaid
sequenceDiagram
    participant User
    participant Web
    participant AppService
    participant ManageTargetsUC
    participant Repositories

    User->>Web: Click "Scinder"
    Web->>AppService: get_next_non_actualized_iteration()
    AppService->>ManageTargetsUC: get_next_non_actualized_iteration()
    ManageTargetsUC-->>Web: Default split date

    User->>Web: Configure split (date, amount, period)
    Web->>AppService: split_planned_operation_at_date() or split_budget_at_date()
    AppService->>ManageTargetsUC: split_planned_operation_at_date() or split_budget_at_date()

    ManageTargetsUC->>Repositories: Load original target
    ManageTargetsUC->>Repositories: Terminate original (set expiration_date)
    ManageTargetsUC->>Repositories: Create new target with new values
    ManageTargetsUC->>Repositories: Migrate links for iterations >= split_date
    ManageTargetsUC-->>Web: New target created
```

### Split Data Flow

```mermaid
flowchart LR
    subgraph Before Split
        A[Original PlannedOp/Budget]
        A -->|links| L1[Link Jan]
        A -->|links| L2[Link Feb]
        A -->|links| L3[Link Mar]
        A -->|links| L4[Link Apr]
    end

    subgraph After Split at Mar
        B[Original - terminated Feb 28]
        B -->|links| L1x[Link Jan]
        B -->|links| L2x[Link Feb]

        C[New - starts Mar 1]
        C -->|links| L3x[Link Mar]
        C -->|links| L4x[Link Apr]
    end
```

### Key Behaviors

- **Termination**: Original element's `expiration_date` is set to `split_date - 1 day`
- **Creation**: New element inherits the original's description and category
- **Link Migration**: All links with `iteration_date >= split_date` are moved to the new
  target. The `target_id` is updated; `target_type` and `iteration_date` remain
  unchanged.
- **Manual links preserved**: Both manual and automatic links are migrated

### Validation Rules

- Split date must be strictly after the original's `start_date`
- Target must have a periodic date range (`RecurringDateRange` or `RecurringDay`)
- Non-periodic elements cannot be split

### ManageTargetsUseCase Methods

- `get_next_non_actualized_iteration(target_type, target_id)`: Finds the first iteration
  without a linked operation (used as default split date)
- `split_planned_operation_at_date(operation_id, split_date, new_amount, new_period)`:
  Splits a PlannedOperation
- `split_budget_at_date(budget_id, split_date, new_amount, new_period, new_duration)`:
  Splits a Budget (includes duration parameter)

ApplicationService delegates these calls to ManageTargetsUseCase.

## Ending a Recurrence

`end_planned_operation(operation_id, end_date)` and `end_budget(budget_id, end_date)`
set the `expiration_date` of a recurring target. The web app's **End now** button calls
them with today's date.

- **Past kept as it is**: links and decisions on the remaining iterations stay, and no
  heuristic matching runs again. A full update would delete the automatic links and
  recreate only those the current keywords still find.
- **Dropped iterations cleaned**: links to an iteration the target no longer produces
  are deleted, manual ones included. For a planned operation, so are the decisions on
  such iterations.
- **Running budget period**: a budget iteration ending after `end_date` is dropped, so
  ending a monthly budget mid-month drops the current month.

The button appears only when the first iteration is over and the target has not ended
yet. Ending earlier would keep nothing, and ending an ended target would extend it.

## Iteration Amounts

One iteration of a recurring planned operation or budget can have its own amount, which
replaces the usual amount for that iteration only. A budget iteration is its period,
identified by the period's start date.

- **Reading**: `amount_of(iteration_date)` returns the iteration's own amount, or else
  `usual_amount_of(iteration_date)`, which is the amount of its month in the yearly
  profile, or else the usual one. The forecast balance, the month view, the gaps card,
  matching and the overdue card all read it.
- **Zero**: an iteration whose amount is zero is not expected. It is not forecast, never
  late, never offered for linking, and the matcher links nothing to it.
- **Setting**: `set_iteration_amount(target_type, target_id, iteration_date, amount)`
  stores the amount and matches the unlinked operations again. An amount equal to
  `usual_amount_of` for that iteration removes the stored amount.
- **Validation**: the target must be recurring, the date must start one of its
  iterations, and the amount must have the target's currency. A budget period keeps the
  budget's sign or is zero, since a linked operation only ever reduces what is left of a
  budget. A planned operation may change sign, such as a yearly regularization that
  turns into a refund.

The iteration amounts follow their target:

- **Edit**: the amounts of iterations the edited target no longer produces are deleted,
  the others stay. Each amount is absolute, so editing the usual amount leaves them as
  they are.
- **End**: the amounts of the dropped iterations are deleted.
- **Split**: the amounts of iterations from the split date onwards move to the new
  target, unless its new period no longer produces them.
- **Delete**: the amounts go with the target.

## Yearly Profile

`month_amounts` gives a recurring target one amount per calendar month, 1 for January.
Each iteration takes the amount of the month its start date falls in, every year. A
month left out keeps the usual amount, and a zero month has no iteration, as above.

- **Scope**: only a recurrence of one month or less takes a profile, as
  `takes_month_amounts` decides: daily, weekly up to four weeks, or monthly. A longer
  period has few iterations, and each can take its own amount. The constructor refuses a
  profile on any other date range, so code that cuts one period out of a recurrence
  passes `month_amounts={}`.
- **Sign**: a budget's month keeps the budget's sign or is zero, for the same reason as
  a period's amount. A planned operation's month may have either sign.
- **Storage**: the profile is part of the target. Saving the target replaces its rows in
  `month_amounts`, and the edit form sends all twelve months.
- **Split**: both parts keep the profile, unless the new period is longer than a month.
- **Resuming**: the profile is keyed by calendar month, so the actualizer restarting a
  recurrence after the balance date needs no remapping, unlike the iteration amounts.

## Status Filtering

The management list shows only active targets by default; unticking "active only" shows
the others too. A target is active when its last date is after today, or when it starts
today or later. A target ended with **End now** therefore leaves the default list on the
same day.
