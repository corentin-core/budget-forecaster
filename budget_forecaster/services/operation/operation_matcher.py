"""Match operations to operation ranges."""
from datetime import date, timedelta
from typing import Any, Iterable, Iterator

from budget_forecaster.core.date_range import DateRangeInterface
from budget_forecaster.core.types import IterationDate
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.operation_link import OperationLink
from budget_forecaster.domain.operation.operation_range import OperationRange


class OperationMatcher:  # pylint: disable=too-many-public-methods
    """Check if an operation matches an operation range."""

    def __init__(
        self,
        operation_range: OperationRange,
        description_hints: set[str] | None = None,
        approximation_date_range: timedelta = timedelta(days=5),
        approximation_amount_ratio: float = 0.05,
        operation_links: tuple[OperationLink, ...] = (),
    ):
        """Initialize the matcher.

        Args:
            operation_range: The operation range to match against.
            description_hints: Keywords that must appear in operation descriptions.
            approximation_date_range: Tolerance for date matching.
            approximation_amount_ratio: Tolerance ratio for amount matching.
            operation_links: Tuple of OperationLinks for this target.
                Links take priority over heuristic matching.
        """
        self._operation_range = operation_range
        self._description_hints = description_hints or set()
        self._approximation_date_range = approximation_date_range
        self._approximation_amount_ratio = approximation_amount_ratio
        self._operation_links = operation_links

        # Validate operation links
        for link in operation_links:
            self._validate_iteration_date(link.iteration_date)

    @property
    def operation_range(self) -> OperationRange:
        """The operation range to match."""
        return self._operation_range

    @property
    def description_hints(self) -> set[str]:
        """The description hints to match."""
        return self._description_hints

    @property
    def approximation_date_range(self) -> timedelta:
        """The approximation date range to match."""
        return self._approximation_date_range

    @property
    def approximation_amount_ratio(self) -> float:
        """The approximation amount ratio to match."""
        return self._approximation_amount_ratio

    @property
    def operation_links(self) -> tuple[OperationLink, ...]:
        """Tuple of OperationLinks for this target."""
        return self._operation_links

    def _validate_iteration_date(self, iteration_date: IterationDate) -> None:
        """Validate that iteration_date is a valid iteration of the operation range.

        Args:
            iteration_date: The date to validate.

        Raises:
            ValueError: If the date is not a valid iteration.
        """
        dr = self._operation_range.date_range.current_date_range(iteration_date)
        if dr is None or dr.start_date != iteration_date:
            raise ValueError(
                f"Invalid iteration date {iteration_date} for operation range "
                f"'{self._operation_range.description}'"
            )

    def is_linked(self, operation: HistoricOperation) -> bool:
        """Check if operation has a link to this matcher's operation_range.

        Args:
            operation: The historic operation to check.

        Returns:
            True if the operation has a link, False otherwise.
        """
        return any(
            link.operation_unique_id == operation.unique_id
            for link in self._operation_links
        )

    def get_iteration_for_operation(
        self, operation: HistoricOperation
    ) -> IterationDate | None:
        """Get the specific iteration date this operation is linked to.

        For linked operations, returns the stored iteration date.
        For heuristic matches, returns None (caller should use date proximity).

        Args:
            operation: The historic operation to check.

        Returns:
            The iteration date if linked, None otherwise.
        """
        for link in self._operation_links:
            if link.operation_unique_id == operation.unique_id:
                return link.iteration_date
        return None

    def update_params(
        self,
        description_hints: set[str] | None = None,
        approximation_date_range: timedelta = timedelta(days=5),
        approximation_amount_ratio: float = 0.05,
    ) -> "OperationMatcher":
        """Update the params of the matcher."""
        self._description_hints = description_hints or self.description_hints
        self._approximation_date_range = approximation_date_range
        self._approximation_amount_ratio = approximation_amount_ratio
        return self

    def _out_of_range(self, operation: HistoricOperation) -> bool:
        initial_date = self.operation_range.date_range.start_date
        last_date = self.operation_range.date_range.last_date
        return (
            operation.operation_date < initial_date - self.approximation_date_range
            or operation.operation_date
            > last_date
            + (self.approximation_date_range if last_date < date.max else timedelta(0))
        )

    def match_description(self, operation: HistoricOperation) -> bool:
        """Check if the description of the operation matches the given hints."""
        if self.description_hints:
            return all(hint in operation.description for hint in self.description_hints)
        return False

    def match_amount(self, operation: HistoricOperation) -> bool:
        """Check if the amount of the operation is close to the amount of the
        iteration it falls on. An iteration set to zero matches nothing."""
        iteration = self.operation_range.date_range.current_date_range(
            operation.operation_date,
            approx_before=self.approximation_date_range,
            approx_after=self.approximation_date_range,
        )
        expected = (
            self.operation_range.amount_of(iteration.start_date)
            if iteration is not None
            else self.operation_range.amount
        )
        if expected == 0:
            return False
        return (
            abs(operation.amount - expected)
            <= abs(expected) * self.approximation_amount_ratio
        )

    def match_category(self, operation: HistoricOperation) -> bool:
        """Check if the category of the operation matches the category of the operation range."""
        return operation.category == self.operation_range.category

    def match_date_range(self, operation: HistoricOperation) -> bool:
        """Check if the date of the operation is within the time range of the operation range."""
        return self.operation_range.date_range.is_within(
            operation.operation_date,
            approx_before=self.approximation_date_range,
            approx_after=self.approximation_date_range,
        )

    def match_except_category(self, operation: HistoricOperation) -> bool:
        """Check if the operation would match once given this target's category.

        Requires description hints: without them, any operation of the right
        amount and date would take the category.
        """
        return (
            not self._out_of_range(operation)
            and self.match_description(operation)
            and self.match_amount(operation)
            and self.match_date_range(operation)
        )

    def _match_heuristic(self, operation: HistoricOperation) -> bool:
        """Check if the operation matches using heuristic rules only.

        This method applies the original matching logic without considering
        operation links.

        Args:
            operation: The historic operation to check.

        Returns:
            True if the operation matches heuristically, False otherwise.
        """
        return (
            not self._out_of_range(operation)
            and (not self.description_hints or self.match_description(operation))
            and self.match_amount(operation)
            and self.match_category(operation)
            and self.match_date_range(operation)
        )

    def match(self, operation: HistoricOperation) -> bool:
        """Check if the operation matches the planned operation.

        Operation links take priority over heuristic matching. If an operation
        has a link to this matcher's operation range, it will match
        regardless of heuristic criteria.

        Args:
            operation: The historic operation to check.

        Returns:
            True if the operation matches (via link or heuristically).
        """
        # Operation links take priority
        if self.is_linked(operation):
            return True

        # Fall back to heuristic matching
        return self._match_heuristic(operation)

    def matches(
        self, operations: Iterable[HistoricOperation]
    ) -> Iterator[HistoricOperation]:
        """Get operations matching the operation range"""
        for operation in operations:
            if self.match(operation):
                yield operation

    def latest_matching_operations(
        self, current_date: date, operations: Iterable[HistoricOperation]
    ) -> Iterator[HistoricOperation]:
        """Returns the operations matching the last time range and close to current date."""
        for operation in self.matches(operations):
            if operation.date_range.is_within(
                current_date, approx_after=self.approximation_date_range
            ):
                yield operation

    def late_date_ranges(
        self, current_date: date, operations: Iterable[HistoricOperation]
    ) -> Iterator[DateRangeInterface]:
        """Returns the date ranges which are late and close to current date."""
        not_assigned_operations = {
            op.unique_id: op for op in operations if self.match(op)
        }
        for dr in self.operation_range.date_range.iterate_over_date_ranges(
            current_date - self.approximation_date_range
        ):
            if dr.is_future(current_date):
                return
            if not dr.is_within(
                current_date, approx_after=self.approximation_date_range
            ):
                continue
            for operation in not_assigned_operations.values():
                if dr.is_within(
                    operation.operation_date,
                    approx_before=self.approximation_date_range,
                    approx_after=self.approximation_date_range,
                ):
                    # the date range was executed
                    not_assigned_operations.pop(operation.unique_id)
                    break
            else:
                yield dr

    def anticipated_date_ranges(
        self, current_date: date, operations: Iterable[HistoricOperation]
    ) -> Iterator[tuple[DateRangeInterface, HistoricOperation]]:
        """Returns the date ranges which are anticipated and close to current date."""
        not_assigned_operations = {
            op.unique_id: op
            for op in self.latest_matching_operations(current_date, operations)
        }
        for dr in self.operation_range.date_range.iterate_over_date_ranges(
            current_date - self.approximation_date_range
        ):
            if not dr.is_future(current_date):
                continue
            if not dr.is_within(
                current_date, approx_before=self.approximation_date_range
            ):
                # the date range is too far in the future
                return
            for operation in not_assigned_operations.values():
                if dr.is_within(
                    operation.operation_date,
                    approx_before=self.approximation_date_range,
                ):
                    # the date range was executed with anticipation
                    not_assigned_operations.pop(operation.unique_id)
                    yield dr, operation
                    break

    def replace(self, **kwargs: Any) -> "OperationMatcher":
        """Return a new instance of the operation matcher with the given parameters replaced.

        Note: If operation_range is replaced, operation_links are cleared because
        the existing links reference iterations of the old operation range.
        """
        new_operation_range = kwargs.get("operation_range", self.operation_range)
        if not isinstance(new_operation_range, OperationRange):
            raise TypeError(
                f"operation_range must be OperationRange, got {type(new_operation_range)}"
            )

        # Clear links if operation_range changes (links are tied to specific iterations)
        preserve_links = new_operation_range is self.operation_range

        return OperationMatcher(
            operation_range=new_operation_range,
            description_hints=self.description_hints,
            approximation_date_range=self.approximation_date_range,
            approximation_amount_ratio=self.approximation_amount_ratio,
            operation_links=self._operation_links if preserve_links else (),
        )
