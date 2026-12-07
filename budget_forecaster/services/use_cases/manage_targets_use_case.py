"""Use case for managing planned operations and budgets (CRUD + split)."""

import logging
from datetime import date
from typing import TypeVar

from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import RecurringDateRange
from budget_forecaster.core.types import (
    BudgetId,
    IterationAction,
    IterationDate,
    LinkType,
    MatcherKey,
    OperationId,
    PlannedOperationId,
    TargetId,
)
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.operation_link import OperationLink
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.infrastructure.persistence.persistent_account import (
    PersistentAccount,
)
from budget_forecaster.services.forecast.forecast_service import ForecastService
from budget_forecaster.services.operation.iteration_resolution_service import (
    IterationResolutionService,
)
from budget_forecaster.services.operation.operation_link_service import (
    OperationLinkService,
)
from budget_forecaster.services.use_cases.matcher_cache import MatcherCache

logger = logging.getLogger(__name__)


_Target = TypeVar("_Target", PlannedOperation, Budget)


def _produces_iteration(
    target: PlannedOperation | Budget, iteration_date: date
) -> bool:
    """Whether the target's date range still yields that iteration."""
    for date_range in target.date_range.iterate_over_date_ranges(
        from_date=iteration_date
    ):
        if date_range.start_date == iteration_date:
            return True
        if date_range.start_date > iteration_date:
            return False
    return False


def _ended_on(target: _Target, end_date: date) -> _Target:
    """The target with its recurrence stopped on end_date."""
    if not isinstance(target.date_range, RecurringDateRange):
        raise ValueError(f"Only a recurring target can end: {target.description}")
    return target.replace(
        date_range=target.date_range.replace(expiration_date=end_date)
    )


class ManageTargetsUseCase:
    """CRUD and split operations for planned operations and budgets."""

    def __init__(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        forecast_service: ForecastService,
        persistent_account: PersistentAccount,
        operation_link_service: OperationLinkService,
        iteration_resolution_service: IterationResolutionService,
        matcher_cache: MatcherCache,
    ) -> None:
        self._forecast_service = forecast_service
        self._persistent_account = persistent_account
        self._operation_link_service = operation_link_service
        self._iteration_resolution_service = iteration_resolution_service
        self._matcher_cache = matcher_cache

    # -------------------------------------------------------------------------
    # Planned operation CRUD
    # -------------------------------------------------------------------------

    def add_planned_operation(self, op: PlannedOperation) -> PlannedOperation:
        """Add a new planned operation and create heuristic links.

        Args:
            op: Planned operation to add (id should be None).

        Returns:
            The newly created planned operation with its assigned ID.
        """
        new_op = self._forecast_service.add_planned_operation(op)

        self._matcher_cache.add_matcher(new_op)

        if new_op.id is not None:
            operations = self._persistent_account.account.operations
            created_links = self._operation_link_service.create_heuristic_links(
                operations,
                {MatcherKey(LinkType.PLANNED_OPERATION, new_op.id): new_op.matcher},
            )
            logger.debug(
                "Created %d links for new planned operation %d",
                len(created_links),
                new_op.id,
            )

        return new_op

    def update_planned_operation(self, op: PlannedOperation) -> PlannedOperation:
        """Update a planned operation and recalculate its links.

        Args:
            op: Planned operation with updated values (id must not be None).

        Returns:
            The updated planned operation.
        """
        if op.id is None:
            raise ValueError("Planned operation must have a valid ID for update")

        self._forecast_service.update_planned_operation(op)
        # The edited operation comes without its iteration amounts: read them back.
        updated_op = self._drop_orphan_iteration_amounts(
            LinkType.PLANNED_OPERATION,
            self._forecast_service.get_planned_operation_by_id(op.id),
        )

        self._matcher_cache.add_matcher(updated_op)

        self._operation_link_service.delete_automatic_links_for_target(
            LinkType.PLANNED_OPERATION, op.id
        )
        operations = self._persistent_account.account.operations
        created_links = self._operation_link_service.create_heuristic_links(
            operations,
            {MatcherKey(LinkType.PLANNED_OPERATION, op.id): updated_op.matcher},
        )
        logger.debug(
            "Recalculated %d links for planned operation %d",
            len(created_links),
            op.id,
        )

        self._drop_orphan_resolutions(updated_op)

        return updated_op

    def delete_planned_operation(self, op_id: PlannedOperationId) -> None:
        """Delete a planned operation and its links.

        Args:
            op_id: ID of the planned operation to delete.
        """
        self._operation_link_service.delete_links_for_target(
            LinkType.PLANNED_OPERATION, op_id
        )

        self._matcher_cache.remove_matcher(
            MatcherKey(LinkType.PLANNED_OPERATION, op_id)
        )

        self._forecast_service.delete_planned_operation(op_id)

    # -------------------------------------------------------------------------
    # Budget CRUD
    # -------------------------------------------------------------------------

    def add_budget(self, budget: Budget) -> Budget:
        """Add a new budget and create heuristic links.

        Args:
            budget: Budget to add (id should be None).

        Returns:
            The newly created budget with its assigned ID.
        """
        new_budget = self._forecast_service.add_budget(budget)

        self._matcher_cache.add_matcher(new_budget)

        if new_budget.id is not None:
            operations = self._persistent_account.account.operations
            created_links = self._operation_link_service.create_heuristic_links(
                operations,
                {MatcherKey(LinkType.BUDGET, new_budget.id): new_budget.matcher},
            )
            logger.debug(
                "Created %d links for new budget %d",
                len(created_links),
                new_budget.id,
            )

        return new_budget

    def update_budget(self, budget: Budget) -> Budget:
        """Update a budget and recalculate its links.

        Args:
            budget: Budget with updated values (id must not be None).

        Returns:
            The updated budget.
        """
        if budget.id is None:
            raise ValueError("Budget must have a valid ID for update")

        self._forecast_service.update_budget(budget)
        # The edited budget comes without its iteration amounts: read them back.
        updated_budget = self._drop_orphan_iteration_amounts(
            LinkType.BUDGET, self._forecast_service.get_budget_by_id(budget.id)
        )

        self._matcher_cache.add_matcher(updated_budget)

        self._operation_link_service.delete_automatic_links_for_target(
            LinkType.BUDGET, budget.id
        )
        operations = self._persistent_account.account.operations
        created_links = self._operation_link_service.create_heuristic_links(
            operations,
            {MatcherKey(LinkType.BUDGET, budget.id): updated_budget.matcher},
        )
        logger.debug(
            "Recalculated %d links for budget %d",
            len(created_links),
            budget.id,
        )

        return updated_budget

    def delete_budget(self, budget_id: BudgetId) -> None:
        """Delete a budget and its links.

        Args:
            budget_id: ID of the budget to delete.
        """
        self._operation_link_service.delete_links_for_target(LinkType.BUDGET, budget_id)

        self._matcher_cache.remove_matcher(MatcherKey(LinkType.BUDGET, budget_id))

        self._forecast_service.delete_budget(budget_id)

    # -------------------------------------------------------------------------
    # Split operations
    # -------------------------------------------------------------------------

    def get_next_non_actualized_iteration(
        self,
        target_type: LinkType,
        target_id: TargetId,
    ) -> IterationDate | None:
        """Find the next iteration that has no linked operation.

        Args:
            target_type: Type of target (PLANNED_OPERATION or BUDGET).
            target_id: ID of the target.

        Returns:
            The date of the next non-actualized iteration, or None if not found.
        """
        match target_type:
            case LinkType.PLANNED_OPERATION:
                target: PlannedOperation | Budget = (
                    self._forecast_service.get_planned_operation_by_id(target_id)
                )
            case LinkType.BUDGET:
                target = self._forecast_service.get_budget_by_id(target_id)

        if target.id is None:
            return None

        if not isinstance(target.date_range, RecurringDateRange):
            return None

        links = self._operation_link_service.load_links_for_target(target)
        actualized_dates = {link.iteration_date for link in links}

        today = date.today()
        for time_range in target.date_range.iterate_over_date_ranges(today):
            if time_range.start_date not in actualized_dates:
                return time_range.start_date

        return None

    def split_planned_operation_at_date(
        self,
        operation_id: OperationId,
        split_date: date,
        new_amount: Amount | None = None,
        new_period: relativedelta | None = None,
    ) -> PlannedOperation:
        """Split a planned operation at the given date.

        This terminates the original operation the day before split_date,
        creates a new operation starting at split_date with the updated values,
        and migrates links for iterations >= split_date to the new operation.

        Args:
            operation_id: ID of the planned operation to split.
            split_date: Date from which the new values apply.
            new_amount: New amount (if None, keeps the original).
            new_period: New period (if None, keeps the original).

        Returns:
            The newly created PlannedOperation.

        Raises:
            PlannedOperationNotFoundError: If the operation doesn't exist.
            ValueError: If the operation isn't periodic.
        """
        original = self._forecast_service.get_planned_operation_by_id(operation_id)

        terminated, continuation = original.split_at(split_date, new_amount, new_period)

        self._forecast_service.update_planned_operation(terminated)
        self._matcher_cache.add_matcher(terminated)
        new_op = self._forecast_service.add_planned_operation(continuation)

        if new_op.id is not None:
            self._migrate_links_after_split(
                LinkType.PLANNED_OPERATION,
                operation_id,
                new_op.id,
                split_date,
            )
            self._migrate_resolutions_after_split(operation_id, new_op.id, split_date)
            new_op = self._move_iteration_amounts_after_split(
                LinkType.PLANNED_OPERATION, original, new_op
            )
        self._matcher_cache.add_matcher(new_op)

        logger.info(
            "Split planned operation %d at %s, created new operation %d",
            operation_id,
            split_date,
            new_op.id,
        )

        return new_op

    def split_budget_at_date(
        self,
        budget_id: BudgetId,
        split_date: date,
        new_amount: Amount | None = None,
        new_period: relativedelta | None = None,
        new_duration: relativedelta | None = None,
    ) -> Budget:
        """Split a budget at the given date.

        This terminates the original budget the day before split_date,
        creates a new budget starting at split_date with the updated values,
        and migrates links for iterations >= split_date to the new budget.

        Args:
            budget_id: ID of the budget to split.
            split_date: Date from which the new values apply.
            new_amount: New amount (if None, keeps the original).
            new_period: New period (if None, keeps the original).
            new_duration: New duration (if None, keeps the original).

        Returns:
            The newly created Budget.

        Raises:
            BudgetNotFoundError: If the budget doesn't exist.
            ValueError: If the budget isn't periodic.
        """
        original = self._forecast_service.get_budget_by_id(budget_id)

        terminated, continuation = original.split_at(
            split_date, new_amount, new_period, new_duration
        )

        self._forecast_service.update_budget(terminated)
        self._matcher_cache.add_matcher(terminated)
        new_budget = self._forecast_service.add_budget(continuation)

        if new_budget.id is not None:
            self._migrate_links_after_split(
                LinkType.BUDGET,
                budget_id,
                new_budget.id,
                split_date,
            )
            new_budget = self._move_iteration_amounts_after_split(
                LinkType.BUDGET, original, new_budget
            )
        self._matcher_cache.add_matcher(new_budget)

        logger.info(
            "Split budget %d at %s, created new budget %d",
            budget_id,
            split_date,
            new_budget.id,
        )

        return new_budget

    def end_planned_operation(
        self, operation_id: PlannedOperationId, end_date: date
    ) -> PlannedOperation:
        """Stop a recurring planned operation on end_date, keeping its past.

        Links, decisions and amounts on the iterations that remain are kept as they
        are, without matching again: only those on the dropped iterations go.

        Raises:
            PlannedOperationNotFoundError: If the operation doesn't exist.
            ValueError: If the operation isn't periodic.
        """
        original = self._forecast_service.get_planned_operation_by_id(operation_id)
        ended = self._drop_orphan_iteration_amounts(
            LinkType.PLANNED_OPERATION,
            self._forecast_service.update_planned_operation(
                _ended_on(original, end_date)
            ),
        )
        self._matcher_cache.add_matcher(ended)
        self._drop_orphan_links(ended)
        self._drop_orphan_resolutions(ended)
        logger.info("Ended planned operation %d on %s", operation_id, end_date)
        return ended

    def end_budget(self, budget_id: BudgetId, end_date: date) -> Budget:
        """Stop a recurring budget on end_date, keeping its past.

        A period still running on end_date is dropped with the later ones, and so
        are the links to them.

        Raises:
            BudgetNotFoundError: If the budget doesn't exist.
            ValueError: If the budget isn't periodic.
        """
        original = self._forecast_service.get_budget_by_id(budget_id)
        ended = self._drop_orphan_iteration_amounts(
            LinkType.BUDGET,
            self._forecast_service.update_budget(_ended_on(original, end_date)),
        )
        self._matcher_cache.add_matcher(ended)
        self._drop_orphan_links(ended)
        logger.info("Ended budget %d on %s", budget_id, end_date)
        return ended

    # -------------------------------------------------------------------------
    # Iteration amounts
    # -------------------------------------------------------------------------

    def set_iteration_amount(
        self,
        target_type: LinkType,
        target_id: TargetId,
        iteration_date: IterationDate,
        amount: Amount,
    ) -> PlannedOperation | Budget:
        """Give one iteration of a recurring target its own amount.

        An amount equal to the usual one brings the usual amount back. Operations
        not linked yet are matched again against the new amount; existing links
        stay.

        Raises:
            PlannedOperationNotFoundError: If the planned operation doesn't exist.
            BudgetNotFoundError: If the budget doesn't exist.
            ValueError: If the target or the amount does not allow it.
        """
        target = self._get_target(target_type, target_id).with_iteration_amount(
            iteration_date, amount
        )
        if iteration_date in target.iteration_amounts:
            self._forecast_service.set_iteration_amount(
                target_type, target_id, iteration_date, amount.value
            )
        else:
            self._forecast_service.delete_iteration_amount(
                target_type, target_id, iteration_date
            )
        self._matcher_cache.add_matcher(target)
        self._operation_link_service.create_heuristic_links(
            self._persistent_account.account.operations,
            {MatcherKey(target_type, target_id): target.matcher},
        )
        return target

    def _get_target(
        self, target_type: LinkType, target_id: TargetId
    ) -> PlannedOperation | Budget:
        match target_type:
            case LinkType.PLANNED_OPERATION:
                return self._forecast_service.get_planned_operation_by_id(target_id)
            case LinkType.BUDGET:
                return self._forecast_service.get_budget_by_id(target_id)

    def _drop_orphan_iteration_amounts(
        self, target_type: LinkType, target: _Target
    ) -> _Target:
        """Forget the amounts of iterations the target no longer produces.

        Returns the target without them.
        """
        if target.id is None:
            return target
        kept = {}
        for iteration_date, amount in target.iteration_amounts.items():
            if target.produces_iteration(iteration_date):
                kept[iteration_date] = amount
            else:
                self._forecast_service.delete_iteration_amount(
                    target_type, target.id, iteration_date
                )
        if len(kept) == len(target.iteration_amounts):
            return target
        return target.replace(iteration_amounts=kept)

    def _move_iteration_amounts_after_split(
        self, target_type: LinkType, original: _Target, continuation: _Target
    ) -> _Target:
        """Move the amounts the continuation took over from the original's rows.

        Returns the continuation without the amounts it does not produce, which
        a new period can leave behind.
        """
        assert original.id is not None and continuation.id is not None
        kept = {}
        for iteration_date, amount in continuation.iteration_amounts.items():
            self._forecast_service.delete_iteration_amount(
                target_type, original.id, iteration_date
            )
            if continuation.produces_iteration(iteration_date):
                self._forecast_service.set_iteration_amount(
                    target_type, continuation.id, iteration_date, amount.value
                )
                kept[iteration_date] = amount
        if len(kept) == len(continuation.iteration_amounts):
            return continuation
        return continuation.replace(iteration_amounts=kept)

    def _drop_orphan_links(self, target: PlannedOperation | Budget) -> None:
        """Delete the links, manual ones included, to iterations the target no
        longer produces."""
        for link in self._operation_link_service.load_links_for_target(target):
            if not _produces_iteration(target, link.iteration_date):
                self._operation_link_service.delete_link(link.operation_unique_id)

    def _drop_orphan_resolutions(self, op: PlannedOperation) -> None:
        """Forget decisions whose iteration the operation no longer produces.

        An edited start date or period leaves them behind, where they would keep
        weighing on a forecast that has no such iteration.
        """
        if op.id is None:
            return
        for (
            resolution
        ) in self._iteration_resolution_service.get_resolutions_for_planned_operation(
            op.id
        ):
            if not _produces_iteration(op, resolution.iteration_date):
                self._iteration_resolution_service.restore(
                    op.id, resolution.iteration_date
                )
                logger.debug(
                    "Dropped the decision on %s: planned operation %d no longer "
                    "iterates there",
                    resolution.iteration_date,
                    op.id,
                )

    def _migrate_resolutions_after_split(
        self,
        old_operation_id: PlannedOperationId,
        new_operation_id: PlannedOperationId,
        split_date: date,
    ) -> None:
        """Move decisions on iterations from split_date onwards to the new operation.

        Left on the terminated operation they would apply to an iteration it no
        longer has, so a skipped amount would quietly come back.
        """
        service = self._iteration_resolution_service
        for resolution in service.get_resolutions_for_planned_operation(
            old_operation_id
        ):
            if resolution.iteration_date < split_date:
                continue
            if resolution.action is IterationAction.POSTPONE:
                assert resolution.postponed_to is not None
                service.postpone(
                    new_operation_id,
                    resolution.iteration_date,
                    resolution.postponed_to,
                    resolution.note,
                )
            else:
                service.skip(
                    new_operation_id, resolution.iteration_date, resolution.note
                )
            service.restore(old_operation_id, resolution.iteration_date)

    def _migrate_links_after_split(
        self,
        target_type: LinkType,
        old_target_id: TargetId,
        new_target_id: TargetId,
        split_date: date,
    ) -> None:
        """Migrate links from old target to new target for iterations >= split_date.

        Args:
            target_type: Type of target (PLANNED_OPERATION or BUDGET).
            old_target_id: ID of the original target.
            new_target_id: ID of the new target.
            split_date: Date from which links should be migrated.
        """
        match target_type:
            case LinkType.PLANNED_OPERATION:
                old_target: PlannedOperation | Budget = (
                    self._forecast_service.get_planned_operation_by_id(old_target_id)
                )
            case LinkType.BUDGET:
                old_target = self._forecast_service.get_budget_by_id(old_target_id)

        links = self._operation_link_service.load_links_for_target(old_target)

        for link in links:
            if link.iteration_date >= split_date:
                self._operation_link_service.delete_link(link.operation_unique_id)
                new_link = OperationLink(
                    operation_unique_id=link.operation_unique_id,
                    target_type=target_type,
                    target_id=new_target_id,
                    iteration_date=link.iteration_date,
                    is_manual=link.is_manual,
                    notes=link.notes,
                )
                self._operation_link_service.upsert_link(new_link)
                logger.debug(
                    "Migrated link for operation %s from target %d to %d",
                    link.operation_unique_id,
                    old_target_id,
                    new_target_id,
                )
