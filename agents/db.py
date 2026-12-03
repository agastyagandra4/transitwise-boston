import os
from getpass import getpass

import pandas as pd
import snowflake.connector
from dotenv import load_dotenv

load_dotenv()


def get_connection(user="tejastadla"):
    """Connect with the app's key pair if one is configured, otherwise with a password."""
    params = dict(account=os.getenv("SNOWFLAKE_ACCOUNT", "VGIFDCN-FU80974"),
                  warehouse="COMPUTE_WH", database="TRANSITWISE_DB", schema="RAW",
                  login_timeout=30)
    key_file = os.getenv("SNOWFLAKE_PRIVATE_KEY_FILE")
    if key_file:
        params.update(user=os.getenv("SNOWFLAKE_USER", "TW_APP_USER"),
                      role=os.getenv("SNOWFLAKE_ROLE", "TW_APP"),
                      private_key_file=key_file)
    else:
        params.update(user=user,
                      password=os.getenv("SNOWFLAKE_PASSWORD") or getpass("Snowflake password: "))
    return snowflake.connector.connect(**params)


def query_df(conn, sql, params=None):
    """Run a query and return a pandas DataFrame (no pyarrow needed)."""
    cur = conn.cursor()
    cur.execute(sql, params or ())
    cols = [c[0] for c in cur.description]
    return pd.DataFrame(cur.fetchall(), columns=cols)