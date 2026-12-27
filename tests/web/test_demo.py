"""Round trips through the application on the generated demo database."""

from datetime import date

from fastapi import FastAPI

from budget_forecaster.core.types import LinkType


async def test_saving_demo_planned_operations_keeps_their_links(app: FastAPI) -> None:
    """Saving unchanged plans must match the same payments to the same dates."""
    async with app.router.lifespan_context(app):
        repo = app.state.repository

        def payments() -> set[tuple[int, int, date]]:
            return {
                (link.target_id, link.operation_unique_id, link.iteration_date)
                for link in repo.get_all_links()
                if link.target_type == LinkType.PLANNED_OPERATION
            }

        before = payments()
        assert before
        for planned in repo.get_all_planned_operations():
            app.state.app_service.update_planned_operation(planned)

        assert payments() == before
