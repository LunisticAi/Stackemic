"""Start the schema of an application the way application startup does, and report the result."""

import argparse
import json
import sys

from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.services.schema_management.errors import SchemaValidationError
from stackemic.tooling.commands.run_loader import load_stackemic_instance


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", required=True)
    instance = load_stackemic_instance(parser.parse_args().app)
    try:
        initialize_managed_schema_if_needed(instance)
    except SchemaValidationError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "message": str(exc)}))
        return 2
    finally:
        instance.database_runtime.engine.dispose()
    print(json.dumps({"ok": True}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
