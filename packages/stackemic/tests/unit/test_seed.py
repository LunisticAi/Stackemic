"""Tests for the Seed testing utilities.

Tests cover:
- Basic instance creation
- Bulk creation with templates
- Value generators (random_string, random_email, etc.)
- Factory pattern
- Cleanup functionality
- Context manager usage
"""

from __future__ import annotations

import re
import warnings
from unittest.mock import MagicMock

import pytest
from sqlalchemy import ForeignKey, create_engine, event, inspect
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.pool import StaticPool
from stackemic import BaseModel
from stackemic.tooling.testing.seed import Seed, SeedConfig, SeedError, seed, seeded_context


class MockModel:
    """Mock model for testing."""

    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)


_RUNTIME_MODEL_COUNTER = 0


def _make_runtime_model(name: str = "RuntimeSeedModel", tablename: str = "runtime_seed_model"):
    global _RUNTIME_MODEL_COUNTER
    _RUNTIME_MODEL_COUNTER += 1
    unique_name = f"{name}_{_RUNTIME_MODEL_COUNTER}"
    unique_table = f"{tablename}_{_RUNTIME_MODEL_COUNTER}"

    from stackemic import GET, BaseModel

    namespace = {"__tablename__": unique_table}

    @GET("")
    def list_items(self):
        return []

    namespace["list_items"] = list_items
    namespace["name"] = ""
    namespace["__annotations__"] = {"name": str}
    return type(unique_name, (BaseModel,), namespace)


@pytest.fixture
def stored_rows():
    """One mapped model, an open session, and a count of its stored rows."""
    model = _make_runtime_model()
    engine = create_engine("sqlite://", poolclass=StaticPool)
    model.__table__.create(engine)
    with OrmSession(engine) as session:
        yield model, session, lambda: session.query(model).count()
    engine.dispose()


class SeedParent(BaseModel):
    __tablename__ = "seed_parents"
    name: str


class SeedChild(BaseModel):
    __tablename__ = "seed_children"
    parent_id: Mapped[str] = mapped_column(ForeignKey("seed_parents.id"))


@pytest.fixture
def linked_rows():
    """Two models with a foreign key, without a relationship, and a session that checks it."""
    engine = create_engine("sqlite://", poolclass=StaticPool)
    event.listen(engine, "connect", lambda raw, _: raw.execute("PRAGMA foreign_keys=ON"))
    SeedParent.__table__.create(engine)
    SeedChild.__table__.create(engine)
    with OrmSession(engine) as session:
        yield SeedParent, SeedChild, session
    engine.dispose()


class TestSeedBasicCreate:
    """Tests for basic Seed.create functionality."""

    def test_create_single_instance(self):
        """Should create a single model instance."""
        session = MagicMock()

        seeder = Seed(session)
        instance = seeder.create(MockModel, name="Test", value=42)

        assert instance.name == "Test"
        assert instance.value == 42
        session.add.assert_called_once_with(instance)

    def test_create_commits_by_default(self):
        """Should commit by default."""
        session = MagicMock()

        seeder = Seed(session)
        seeder.create(MockModel, name="Test")

        session.commit.assert_called_once()

    def test_create_respects_auto_commit_false(self):
        """Should not commit when auto_commit is False."""
        session = MagicMock()
        config = SeedConfig(auto_commit=False)

        seeder = Seed(session, config=config)
        seeder.create(MockModel, name="Test")

        session.commit.assert_not_called()

    def test_create_respects_explicit_commit_false(self):
        """Should not commit when explicit commit=False."""
        session = MagicMock()

        seeder = Seed(session)
        seeder.create(MockModel, name="Test", commit=False)

        session.commit.assert_not_called()

    def test_create_tracks_created_instances(self):
        """Should track all created instances."""
        session = MagicMock()

        seeder = Seed(session)
        inst1 = seeder.create(MockModel, name="One", commit=False)
        inst2 = seeder.create(MockModel, name="Two", commit=False)

        assert len(seeder._created) == 2
        assert inst1 in seeder._created
        assert inst2 in seeder._created


class TestSeedCreateMany:
    """Tests for Seed.create_many functionality."""

    def test_create_many_creates_correct_count(self):
        """Should create the specified number of instances."""
        session = MagicMock()

        seeder = Seed(session)
        instances = seeder.create_many(MockModel, count=5, name="Test")

        assert len(instances) == 5
        for inst in instances:
            assert inst.name == "Test"

    def test_create_many_substitutes_index(self):
        """Should substitute {i} with the index."""
        session = MagicMock()

        seeder = Seed(session)
        instances = seeder.create_many(
            MockModel, count=3, name="User {i}", email="user{i}@test.com"
        )

        assert instances[0].name == "User 0"
        assert instances[0].email == "user0@test.com"
        assert instances[1].name == "User 1"
        assert instances[2].name == "User 2"

    def test_create_many_commits_once(self):
        """Should commit once after all instances are created."""
        session = MagicMock()

        seeder = Seed(session)
        seeder.create_many(MockModel, count=3, name="Test")

        # Should only commit once at the end, not per-instance
        assert session.commit.call_count == 1


class TestSeedValueGenerators:
    """Tests for static value generator methods."""

    def test_random_string_generates_correct_length(self):
        """random_string should generate string of specified length."""
        generator = Seed.random_string(length=15)
        result = generator()

        assert len(result) == 15
        assert result.isalnum()

    def test_random_string_with_prefix(self):
        """random_string should include prefix."""
        generator = Seed.random_string(length=5, prefix="test_")
        result = generator()

        assert result.startswith("test_")
        assert len(result) == 5 + len("test_")

    def test_random_email_generates_valid_format(self):
        """random_email should generate valid email format."""
        generator = Seed.random_email()
        result = generator()

        assert "@test.example.com" in result
        assert re.match(r"^[a-z]+@[a-z.]+$", result)

    def test_random_email_with_custom_domain(self):
        """random_email should use custom domain."""
        generator = Seed.random_email(domain="myapp.io")
        result = generator()

        assert "@myapp.io" in result

    def test_random_int_within_range(self):
        """random_int should generate values within range."""
        generator = Seed.random_int(min_val=10, max_val=20)

        # Generate several values to test range
        for _ in range(100):
            result = generator()
            assert 10 <= result <= 20

    def test_random_uuid_generates_valid_uuid(self):
        """random_uuid should generate valid UUID string."""
        generator = Seed.random_uuid()
        result = generator()

        # UUID format: 8-4-4-4-12 hex chars
        assert re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", result)

    def test_sequence_generates_numbered_strings(self):
        """sequence should generate incrementing numbered strings."""
        seq = Seed.sequence(start=1, prefix="item_")

        assert next(seq) == "item_1"
        assert next(seq) == "item_2"
        assert next(seq) == "item_3"


class TestSeedResolveValues:
    """Tests for resolving callable value generators."""

    def test_resolves_generator_functions(self):
        """Should call generator functions marked with _seed_generator."""
        session = MagicMock()

        seeder = Seed(session)
        instance = seeder.create(MockModel, name=Seed.random_string(5), commit=False)

        # Should have resolved the generator to an actual string
        assert isinstance(instance.name, str)
        assert len(instance.name) == 5

    def test_leaves_non_generators_unchanged(self):
        """Should not modify non-generator values."""
        session = MagicMock()

        seeder = Seed(session)
        instance = seeder.create(MockModel, name="Static", value=42, commit=False)

        assert instance.name == "Static"
        assert instance.value == 42


class TestSeedFactory:
    """Tests for factory decorator pattern."""

    def test_factory_creates_single_instance(self):
        """Factory should create single instance by default."""
        session = MagicMock()
        seeder = Seed(session)

        @seeder.factory(MockModel)
        def create_user(i: int) -> dict:
            return {"name": f"User {i}", "value": i * 10}

        user = create_user()

        assert user.name == "User 0"
        assert user.value == 0

    def test_factory_creates_multiple_instances(self):
        """Factory should create multiple instances with count param."""
        session = MagicMock()
        seeder = Seed(session)

        @seeder.factory(MockModel)
        def create_user(i: int) -> dict:
            return {"name": f"User {i}"}

        users = create_user(count=3)

        assert len(users) == 3
        assert users[0].name == "User 0"
        assert users[1].name == "User 1"
        assert users[2].name == "User 2"

    def test_factory_accepts_extra_kwargs(self):
        """Factory should merge extra kwargs."""
        session = MagicMock()
        seeder = Seed(session)

        @seeder.factory(MockModel)
        def create_user(i: int) -> dict:
            return {"name": f"User {i}"}

        user = create_user(extra_field="hello")

        assert user.name == "User 0"
        assert user.extra_field == "hello"


class TestSeedCleanup:
    """Tests for cleanup functionality."""

    def test_cleanup_with_rollback(self):
        """cleanup should rollback session by default."""
        session = MagicMock()

        seeder = Seed(session)
        seeder.create(MockModel, name="Test", commit=False)
        seeder.create(MockModel, name="Test2", commit=False)

        seeder.cleanup(rollback=True)

        session.rollback.assert_called_once()
        assert len(seeder._created) == 0

    def test_cleanup_with_delete(self, stored_rows):
        """cleanup should delete the stored rows when rollback=False."""
        model, session, count = stored_rows
        seeder = Seed(session)
        seeder.create(model, name="Test")
        seeder.create(model, name="Test2", commit=False)
        assert count() == 2

        seeder.cleanup(rollback=False)

        assert count() == 0
        assert len(seeder._created) == 0


class TestSeedDecorator:
    """Tests for the @seed decorator."""

    def test_seed_decorator_provides_seeder(self):
        """@seed should provide a Seed instance to the decorated function."""
        mock_stack = MagicMock()
        mock_session = MagicMock()
        mock_stack.get_session.return_value = mock_session

        @seed(mock_stack)
        def create_data(seeder: Seed, count: int = 2):
            return seeder.create_many(MockModel, count, name="User {i}")

        users = create_data(count=3)

        assert len(users) == 3


class TestSeededContext:
    """Tests for the seeded_context context manager."""

    @pytest.mark.parametrize("auto_commit", [True, False])
    def test_context_removes_its_rows_and_keeps_others(self, stored_rows, auto_commit):
        """The rows are gone after the block, also when each create committed its row."""
        model, session, count = stored_rows
        session.add(model(name="mine"))
        session.commit()

        with seeded_context(session, auto_commit=auto_commit) as seeder:
            assert isinstance(seeder, Seed)
            seeder.create(model, name="Test")
            assert count() == 2

        assert count() == 1
        assert session.query(model).one().name == "mine"

    def test_context_cleans_up_after_a_failed_test(self, stored_rows):
        """An error in the block reaches the caller, and the rows are gone."""
        model, session, count = stored_rows

        with pytest.raises(RuntimeError, match="test failed"):
            with seeded_context(session) as seeder:
                seeder.create(model, name="Test")
                raise RuntimeError("test failed")

        assert count() == 0

    def test_context_removes_rows_that_refer_to_each_other(self, linked_rows):
        """The rows go in reverse order, also without a relationship between the models."""
        parent, child, session = linked_rows

        with seeded_context(session) as seeder:
            owner = seeder.create(parent, name="a")
            seeder.create(child, parent_id=owner.id)

        assert (session.query(parent).count(), session.query(child).count()) == (0, 0)

    def test_context_removes_a_row_that_refers_to_a_later_one(self, linked_rows):
        parent, child, session = linked_rows

        with seeded_context(session) as seeder:
            owner = seeder.create(parent, name="first")
            linked = seeder.create(child, parent_id=owner.id)
            linked.parent_id = seeder.create(parent, name="later").id
            session.commit()

        assert (session.query(parent).count(), session.query(child).count()) == (0, 0)

    def test_a_strict_warning_stops_no_other_deletion(self, linked_rows):
        parent, child, session = linked_rows

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            with pytest.raises(UserWarning, match="stay in the database"):
                with seeded_context(session) as seeder:
                    seeder.create(parent, name="gone")
                    kept = seeder.create(parent, name="kept")
                    session.add(child(parent_id=kept.id))
                    session.commit()

        assert [row.name for row in session.query(parent)] == ["kept"]

    def test_context_accepts_a_row_that_the_test_deleted(self, linked_rows):
        parent, _, session = linked_rows

        with seeded_context(session) as seeder:
            seeder.create(parent, name="a")
            gone = seeder.create(parent, name="b")
            with OrmSession(session.get_bind()) as other:
                other.delete(other.get(parent, gone.id))
                other.commit()

        assert session.query(parent).count() == 0

    def test_the_warning_names_a_cycle_as_a_cause(self, linked_rows):
        _, _, session = linked_rows

        class SeedPerson(BaseModel):
            __tablename__ = "seed_people"
            boss_id: Mapped[str | None] = mapped_column(ForeignKey("seed_people.id"))

        SeedPerson.__table__.create(session.get_bind())
        with pytest.warns(UserWarning, match="or they refer to each other"):
            with seeded_context(session) as seeder:
                first = seeder.create(SeedPerson)
                first.boss_id = seeder.create(SeedPerson, boss_id=first.id).id
                session.commit()

        assert session.query(SeedPerson).count() == 2

    def test_context_names_a_row_that_must_stay(self, linked_rows):
        """A row of the test keeps its parent; the other seeded rows are gone."""
        parent, child, session = linked_rows

        with pytest.warns(UserWarning, match="stay in the database: SeedParent "):
            with seeded_context(session) as seeder:
                kept = seeder.create(parent, name="kept")
                seeder.create(parent, name="gone")
                session.add(child(parent_id=kept.id))
                session.commit()

        assert [row.name for row in session.query(parent)] == ["kept"]

    def test_context_skips_cleanup_when_disabled(self):
        """seeded_context should not cleanup when cleanup_on_exit=False."""
        session = MagicMock()

        with seeded_context(session, cleanup_on_exit=False) as seeder:
            seeder.create(MockModel, name="Test", commit=False)

        session.rollback.assert_not_called()


class TestSeedConfig:
    """Tests for SeedConfig options."""

    def test_random_seed_makes_results_reproducible(self):
        """Setting random_seed should make random values reproducible."""
        session1 = MagicMock()
        session2 = MagicMock()

        config = SeedConfig(random_seed=12345)

        Seed(session1, config=config)
        val1 = Seed.random_string(10)()

        # Reset with same seed
        config2 = SeedConfig(random_seed=12345)
        Seed(session2, config=config2)
        val2 = Seed.random_string(10)()

        assert val1 == val2

    def test_id_prefix_stored_in_config(self):
        """id_prefix should be stored in config."""
        config = SeedConfig(id_prefix="test_")
        assert config.id_prefix == "test_"


class TestSeedError:
    """Tests for SeedError exception."""

    def test_seed_error_raised_on_failure(self):
        """SeedError should be raised when creation fails."""
        session = MagicMock()

        class FailingModel:
            def __init__(self, **kwargs):
                raise ValueError("Intentional failure")

        seeder = Seed(session)

        with pytest.raises(SeedError) as exc_info:
            seeder.create(FailingModel, name="Test")

        assert "FailingModel" in str(exc_info.value)
        assert "Intentional failure" in str(exc_info.value)


class TestRuntimeSeedStartupOrdering:
    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_schema_management_verify_blocks_seed_startup_before_apply(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path,
    ):
        from stackemic import SchemaValidationError, Stack, Stackemic
        from stackemic.databases import SQLite

        model = _make_runtime_model(name="ManualSeedStartup", tablename="manual_seed_startup")
        database = SQLite(str(tmp_path / "manual-seed-startup.db"))
        apply_calls: list[str] = []

        def _record_apply_seeds(self, *args, **kwargs):
            apply_calls.append("called")

        monkeypatch.setattr(Stackemic, "apply_seeds", _record_apply_seeds)

        runtime = Stackemic(
            "seed-manual-schema",
            stacks=[Stack(model)],
            database=database,
            mode="prod",
            project_root=tmp_path,
            schema_management={"mode": "verify"},
            seeds={model: [{"name": "alice"}]},
            seed_on_startup=True,
        )
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
        from stackemic.tooling.testing.helpers import write_initial_revision

        write_initial_revision(runtime)
        with pytest.raises(SchemaValidationError) as exc_info, TestClient(runtime.app):
            pass

        assert exc_info.value.code == "database_missing"
        assert exc_info.value.inspection.database_issue is not None
        assert apply_calls == []

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_default_sqlite_startup_creates_table_then_applies_seed(self, tmp_path):
        from stackemic import Stack, Stackemic
        from stackemic.databases import SQLite

        model = _make_runtime_model(name="DefaultSeedStartup", tablename="default_seed_startup")
        database = SQLite(str(tmp_path / "default-seed-startup.db"))

        runtime = Stackemic(
            "seed-default-startup",
            stacks=[Stack(model)],
            database=database,
            mode="dev",
            project_root=tmp_path,
            seeds={model: [{"name": "alice"}]},
            seed_on_startup=True,
        )
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        with TestClient(runtime.app):
            pass

        resolved = database.build()
        assert inspect(resolved.engine).has_table(model.__tablename__) is True

        db = resolved.session_local()
        try:
            rows = db.query(model).all()
            assert len(rows) == 1
            assert rows[0].name == "alice"
        finally:
            db.close()
