"""SQLAlchemy integration performance benchmarks.

These benchmarks test realistic database operations including:
- Query filtering with SQLAlchemy
- Pagination with real database queries
- Sorting with database ORDER BY
- Full request cycle simulation
"""

from __future__ import annotations

import statistics
import time

import pytest
from sqlalchemy import Boolean, Column, DateTime, Float, Integer, String, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import StaticPool

Base = declarative_base()


class BenchmarkItem(Base):
    """Test model for benchmarking."""

    __tablename__ = "benchmark_items"

    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    category = Column(String(50), nullable=False)
    price = Column(Float, nullable=False)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime)


@pytest.fixture
def db_session():
    """Create an in-memory SQLite database with test data."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()

    # Seed with 1000 records
    from datetime import datetime, timedelta

    categories = ["electronics", "clothing", "books", "food", "sports"]
    items = []
    for i in range(1000):
        items.append(
            BenchmarkItem(
                name=f"Item {i}",
                category=categories[i % len(categories)],
                price=10.0 + (i % 100),
                is_active=i % 10 != 0,  # 90% active
                created_at=datetime.now() - timedelta(days=i % 365),
            )
        )
    session.add_all(items)
    session.commit()

    yield session

    session.close()


class TestFilterByPerformance:
    """Benchmark filter_by with SQLAlchemy queries."""

    def test_simple_equality_filter(self, db_session):
        """Measure simple equality filter performance."""
        from stackemic.query.filtering import filter_by

        start = time.perf_counter()
        iterations = 1000

        for i in range(iterations):
            query = db_session.query(BenchmarkItem)
            query = filter_by(query, category="electronics")
            # Execute to measure real performance
            _ = query.count()

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Should handle at least 500 filtered queries/sec on SQLite
        assert ops_per_sec > 500, f"filter_by too slow: {ops_per_sec:.0f} ops/sec"

    def test_multiple_filters(self, db_session):
        """Measure multiple filters performance."""
        from stackemic.query.filtering import filter_by

        start = time.perf_counter()
        iterations = 500

        for i in range(iterations):
            query = db_session.query(BenchmarkItem)
            query = filter_by(
                query,
                category="electronics",
                is_active=True,
                price__gt=20.0,
            )
            _ = query.count()

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Multiple filters should still be efficient
        assert ops_per_sec > 300, f"Multiple filters too slow: {ops_per_sec:.0f} ops/sec"

    def test_filter_with_in_operator(self, db_session):
        """Measure IN operator filter performance."""
        from stackemic.query.filtering import filter_by

        categories = ["electronics", "clothing", "books"]

        start = time.perf_counter()
        iterations = 500

        for i in range(iterations):
            query = db_session.query(BenchmarkItem)
            query = filter_by(query, category__in=categories)
            _ = query.count()

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        assert ops_per_sec > 300, f"IN filter too slow: {ops_per_sec:.0f} ops/sec"


class TestPaginatePerformance:
    """Benchmark paginate with SQLAlchemy queries."""

    def test_offset_pagination(self, db_session):
        """Measure offset-based pagination performance."""
        from stackemic.query.pagination import paginate

        start = time.perf_counter()
        iterations = 500

        for i in range(iterations):
            query = db_session.query(BenchmarkItem)
            result = paginate(query, page=(i % 50) + 1, per_page=20)
            # Access items to execute query
            _ = len(result.items)

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Paginated queries should be efficient
        assert ops_per_sec > 200, f"Pagination too slow: {ops_per_sec:.0f} ops/sec"

    def test_pagination_with_count(self, db_session):
        """Measure pagination with total count."""
        from stackemic.query.pagination import paginate

        start = time.perf_counter()
        iterations = 200

        for i in range(iterations):
            query = db_session.query(BenchmarkItem)
            result = paginate(query, page=1, per_page=20)
            # Access total to trigger count query
            _ = result.total

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Count queries are slower but should still be reasonable
        assert ops_per_sec > 100, f"Pagination with count too slow: {ops_per_sec:.0f} ops/sec"

    def test_deep_pagination(self, db_session):
        """Measure pagination at high page numbers."""
        from stackemic.query.pagination import paginate

        start = time.perf_counter()
        iterations = 200

        for i in range(iterations):
            query = db_session.query(BenchmarkItem)
            # Deep pagination (page 40-50 of 50 pages)
            result = paginate(query, page=40 + (i % 10), per_page=20)
            _ = len(result.items)

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Deep pagination is slower due to offset
        assert ops_per_sec > 100, f"Deep pagination too slow: {ops_per_sec:.0f} ops/sec"


class TestSortByPerformance:
    """Benchmark sort_by with SQLAlchemy queries."""

    def test_single_sort(self, db_session):
        """Measure single column sort performance."""
        from stackemic.query.sorting import sort_by

        start = time.perf_counter()
        iterations = 500

        for i in range(iterations):
            query = db_session.query(BenchmarkItem)
            query = sort_by(query, "-created_at")
            _ = query.limit(20).all()

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        assert ops_per_sec > 300, f"Single sort too slow: {ops_per_sec:.0f} ops/sec"

    def test_multiple_sorts(self, db_session):
        """Measure multiple column sort performance."""
        from stackemic.query.sorting import sort_by

        start = time.perf_counter()
        iterations = 500

        for i in range(iterations):
            query = db_session.query(BenchmarkItem)
            query = sort_by(query, "category,-price,name")
            _ = query.limit(20).all()

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        assert ops_per_sec > 200, f"Multiple sorts too slow: {ops_per_sec:.0f} ops/sec"


class TestCombinedQueryPerformance:
    """Benchmark combined filter + sort + paginate operations."""

    def test_full_query_pipeline(self, db_session):
        """Measure realistic query with filter + sort + paginate."""
        from stackemic.query.filtering import filter_by
        from stackemic.query.pagination import paginate
        from stackemic.query.sorting import sort_by

        start = time.perf_counter()
        iterations = 200

        for i in range(iterations):
            query = db_session.query(BenchmarkItem)

            # Apply filter
            query = filter_by(query, is_active=True, category="electronics")

            # Apply sort
            query = sort_by(query, "-price")

            # Apply pagination
            result = paginate(query, page=(i % 10) + 1, per_page=20)

            # Execute
            _ = len(result.items)

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Full pipeline should still be reasonable
        assert ops_per_sec > 100, f"Full query pipeline too slow: {ops_per_sec:.0f} ops/sec"

    def test_complex_filter_pipeline(self, db_session):
        """Measure complex filtering with multiple conditions."""
        from stackemic.query.filtering import filter_by
        from stackemic.query.pagination import paginate

        start = time.perf_counter()
        iterations = 200

        for i in range(iterations):
            query = db_session.query(BenchmarkItem)

            # Complex filter
            query = filter_by(
                query,
                is_active=True,
                category__in=["electronics", "books"],
                price__gt=15.0,
                price__lt=80.0,
            )

            result = paginate(query, page=1, per_page=20)
            _ = len(result.items)

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        assert ops_per_sec > 100, f"Complex filter pipeline too slow: {ops_per_sec:.0f} ops/sec"


class TestQueryOverhead:
    """Measure the overhead added by Stackemic query helpers vs raw SQLAlchemy."""

    def test_filter_overhead(self, db_session):
        """Compare filter_by overhead vs raw SQLAlchemy filter."""
        from stackemic.query.filtering import filter_by

        overhead_samples = []
        for _ in range(3):
            # Raw SQLAlchemy
            start = time.perf_counter()
            for _ in range(500):
                query = db_session.query(BenchmarkItem).filter(
                    BenchmarkItem.category == "electronics"
                )
                _ = query.count()
            raw_time = time.perf_counter() - start

            # With Stackemic filter_by
            start = time.perf_counter()
            for _ in range(500):
                query = db_session.query(BenchmarkItem)
                query = filter_by(query, category="electronics")
                _ = query.count()
            stackemic_time = time.perf_counter() - start

            overhead_percent = ((stackemic_time - raw_time) / max(raw_time, 1e-9)) * 100
            overhead_samples.append(overhead_percent)

        median_overhead = statistics.median(overhead_samples)
        # Median overhead guard to reduce single-run timing noise on CI/dev machines.
        assert median_overhead < 125, (
            f"filter_by median overhead too high: {median_overhead:.1f}% "
            f"(samples={overhead_samples})"
        )

    def test_pagination_overhead(self, db_session):
        """Compare paginate overhead vs raw SQLAlchemy limit/offset."""
        from stackemic.query.pagination import paginate

        # Raw SQLAlchemy
        start = time.perf_counter()
        for _ in range(500):
            query = db_session.query(BenchmarkItem)
            # paginate() performs a total count + a limited page query; mirror that here
            _ = query.count()
            items = query.offset(0).limit(20).all()
            _ = len(items)
        raw_time = time.perf_counter() - start

        # With Stackemic paginate
        start = time.perf_counter()
        for _ in range(500):
            query = db_session.query(BenchmarkItem)
            result = paginate(query, page=1, per_page=20)
            _ = len(result.items)
        stackemic_time = time.perf_counter() - start

        overhead_percent = ((stackemic_time - raw_time) / raw_time) * 100

        # Overhead should be less than 150% (pagination does more work - count, result object)
        assert overhead_percent < 150, f"paginate overhead too high: {overhead_percent:.1f}%"


class TestBulkOperations:
    """Benchmark bulk database operations."""

    def test_bulk_insert_simulation(self, db_session):
        """Measure bulk insert performance."""
        start = time.perf_counter()

        # Create 500 new items
        items = []
        for i in range(500):
            items.append(
                BenchmarkItem(
                    name=f"Bulk Item {i}",
                    category="bulk",
                    price=99.99,
                    is_active=True,
                )
            )

        db_session.add_all(items)
        db_session.commit()

        elapsed = time.perf_counter() - start
        items_per_sec = 500 / elapsed

        # Should insert at least 1000 items/sec on SQLite
        assert items_per_sec > 1000, f"Bulk insert too slow: {items_per_sec:.0f} items/sec"

    def test_bulk_update_via_filter(self, db_session):
        """Measure bulk update performance."""
        start = time.perf_counter()
        iterations = 100

        for _ in range(iterations):
            # Bulk update all electronics to inactive
            db_session.query(BenchmarkItem).filter(BenchmarkItem.category == "electronics").update(
                {"is_active": False}, synchronize_session=False
            )
            db_session.commit()

            # Reset for next iteration
            db_session.query(BenchmarkItem).filter(BenchmarkItem.category == "electronics").update(
                {"is_active": True}, synchronize_session=False
            )
            db_session.commit()

        elapsed = time.perf_counter() - start
        ops_per_sec = iterations / elapsed

        # Bulk updates should be efficient
        assert ops_per_sec > 50, f"Bulk update too slow: {ops_per_sec:.0f} ops/sec"
