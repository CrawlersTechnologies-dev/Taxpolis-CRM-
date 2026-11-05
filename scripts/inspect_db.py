import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django
django.setup()

from django.db import connection

def show_tables():
    print("=================================================================")
    print("              TAXPOLIS POSTGRESQL DATABASE OVERVIEW              ")
    print("=================================================================")
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT table_name 
            FROM information_schema.tables 
            WHERE table_schema = 'public' 
            ORDER BY table_name;
        """)
        tables = [t[0] for t in cursor.fetchall()]
        print(f"Total tables found: {len(tables)}\n")
        print(f"{'TABLE NAME':<40} {'ROW COUNT':<10}")
        print("-" * 52)
        for t in tables:
            try:
                cursor.execute(f'SELECT count(*) FROM "{t}"')
                cnt = cursor.fetchone()[0]
                print(f"{t:<40} {cnt:<10}")
            except Exception as e:
                print(f"{t:<40} [error reading: {e}]")
    print("=================================================================")
    print("Tip: To view rows from a specific table, run:")
    print("  python backend/scripts/inspect_db.py <table_name>")
    print("  Example: python backend/scripts/inspect_db.py cases_case")

def show_table_data(table_name):
    with connection.cursor() as cursor:
        # Check if table exists
        cursor.execute("""
            SELECT column_name, data_type 
            FROM information_schema.columns 
            WHERE table_schema = 'public' AND table_name = %s
            ORDER BY ordinal_position;
        """, [table_name])
        cols = cursor.fetchall()
        if not cols:
            print(f"Error: Table '{table_name}' does not exist in public schema.")
            return

        print(f"\n=== Columns in {table_name} ===")
        for col, dtype in cols:
            print(f" - {col:<25} ({dtype})")

        cursor.execute(f'SELECT count(*) FROM "{table_name}"')
        total = cursor.fetchone()[0]
        print(f"\nTotal rows: {total}")

        # Fetch up to 5 rows
        cursor.execute(f'SELECT * FROM "{table_name}" LIMIT 5')
        rows = cursor.fetchall()
        col_names = [c[0] for c in cols]

        print(f"\n=== Sample data (First {len(rows)} rows) ===")
        for i, row in enumerate(rows, 1):
            print(f"\n--- Row {i} ---")
            for name, val in zip(col_names, row):
                sval = str(val)
                if len(sval) > 80:
                    sval = sval[:77] + "..."
                print(f"  {name:<25}: {sval}")

if __name__ == '__main__':
    if len(sys.argv) > 1:
        show_table_data(sys.argv[1])
    else:
        show_tables()
