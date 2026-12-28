from pathlib import Path

from stackemic.tooling.analysis.rules_body import check_endpoint_body_references
from stackemic.tooling.analysis.source_index import index_source


def _analyze(source: str):
    facts = index_source(Path("/tmp/source.py"), source)
    return check_endpoint_body_references(facts)


def test_valid_session_proxy_reference() -> None:
    source = """
from stackemic import Model, GET, Session

class User(Model):

    @GET()
    def list(self, status):
        return Session.query(User).all()
"""
    diagnostics = _analyze(source)
    assert not any(d.code == "STACKEMIC_ENDPOINT_SELF_PERSISTENCE_FORBIDDEN" for d in diagnostics)
    assert not any(d.code == "STACKEMIC_ENDPOINT_MANUAL_SESSION_FORBIDDEN" for d in diagnostics)


def test_self_query_is_forbidden() -> None:
    source = """
from stackemic import Model, GET

class User(Model):

    @GET()
    def list(self, status):
        return self.query(User).all()
"""
    diagnostics = _analyze(source)
    assert any(d.code == "STACKEMIC_ENDPOINT_SELF_PERSISTENCE_FORBIDDEN" for d in diagnostics)


def test_session_use_is_forbidden() -> None:
    source = """
from stackemic import Model, GET, Session

class User(Model):

    @GET()
    def list(self):
        return Session.use(db_session)
"""
    diagnostics = _analyze(source)
    assert any(d.code == "STACKEMIC_ENDPOINT_MANUAL_SESSION_FORBIDDEN" for d in diagnostics)


def test_create_engine_is_forbidden() -> None:
    source = """
from stackemic import Model, GET

class User(Model):

    @GET()
    def list(self):
        engine = create_engine("sqlite://")
        return engine
"""
    diagnostics = _analyze(source)
    assert any(d.code == "STACKEMIC_ENDPOINT_MANUAL_SESSION_FORBIDDEN" for d in diagnostics)


def test_private_method_body_rules_apply() -> None:
    source = """
from stackemic import Model

class User(Model):

    def helper(self):
        return self.query(User).all()
"""
    diagnostics = _analyze(source)
    assert any(d.code == "STACKEMIC_ENDPOINT_SELF_PERSISTENCE_FORBIDDEN" for d in diagnostics)
    assert any(d.message.startswith("Method 'helper' on model 'User'") for d in diagnostics)


def test_static_methods_and_underscore_methods_are_ignored() -> None:
    source = """
from stackemic import Model

class User(Model):

    @staticmethod
    def tool():
        return self.query(User).all()

    def _hidden(self):
        return self.query(User).all()
"""
    diagnostics = _analyze(source)
    assert diagnostics == []


def test_watch_job_and_network_bodies_are_checked() -> None:
    source = """
from stackemic import Model, Session, watch, job, network

class User(Model):

    @watch("")
    def observe(self):
        return Session.use(db_session)

    @job()
    def run(self):
        return Session.use(db_session)

    @network()
    def call(self):
        return Session.use(db_session)
"""
    diagnostics = _analyze(source)
    manual = [d for d in diagnostics if d.code == "STACKEMIC_ENDPOINT_MANUAL_SESSION_FORBIDDEN"]
    assert len(manual) == 3
    assert {d.message.split("'")[1] for d in manual} == {"observe", "run", "call"}
