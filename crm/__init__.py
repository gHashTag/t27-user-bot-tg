"""CRM core ported from house_bot (schema, migration, outreach safety).

Pure Python stdlib. Never points at production paths by default: configure
CRM_DB_PATH / OUTREACH_SAFETY_DB_PATH explicitly or pass temp paths in tests.
"""
