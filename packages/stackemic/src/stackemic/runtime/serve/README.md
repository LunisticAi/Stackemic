# Runtime Serve

Owns request-time execution, session leases, request-scoped context services, and the
application start/stop hooks (`lifecycle.py`) that run inside the serving lifespan. `startup_report.py`
announces the characteristics of a served application when it is ready.
