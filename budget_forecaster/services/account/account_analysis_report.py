"""Module to define the AccountAnalysisReport class."""
from datetime import date
from typing import NamedTuple

import pandas as pd


class AccountAnalysisReport(NamedTuple):
    """
    A class to represent an account analysis report.
    """

    balance_date: date
    start_date: date
    end_date: date
    months_start: date
    """The first day of the first month of the per-category monthly figures."""
    operations: pd.DataFrame
    forecast: pd.DataFrame
    balance_evolution_per_day: pd.DataFrame
    budget_forecast: pd.DataFrame
    budget_statistics: pd.DataFrame
