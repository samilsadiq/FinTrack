"""fintrack dashboard.  Run:  uv run streamlit run app/dashboard.py"""

import streamlit as st
from common import refresh_sidebar

st.set_page_config(page_title="fintrack", page_icon=":material/account_balance_wallet:", layout="wide")

pages = [
    st.Page("views/overview.py", title="Overview", icon=":material/dashboard:", default=True),
    st.Page("views/spending.py", title="Spending", icon=":material/shopping_cart:"),
    st.Page("views/cashflow.py", title="Cash flow", icon=":material/trending_up:"),
    st.Page("views/budgets.py", title="Budgets", icon=":material/savings:"),
    st.Page("views/transactions.py", title="Transactions", icon=":material/receipt_long:"),
    st.Page("views/category.py", title="Category detail", icon=":material/category:"),
    st.Page("views/splitwise.py", title="Splitwise", icon=":material/group:"),
]
nav = st.navigation(pages)
refresh_sidebar()
nav.run()
