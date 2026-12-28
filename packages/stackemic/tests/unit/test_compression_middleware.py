"""Tests for GZip compression middleware configuration."""

from __future__ import annotations


class TestCompressionConfig:
    """Tests for compression configuration constants."""

    def test_default_compression_size(self):
        """Test default minimum size constant."""
        from stackemic.plugins.middleware import DEFAULT_GZIP_MINIMUM_SIZE

        assert DEFAULT_GZIP_MINIMUM_SIZE == 500

    def test_default_compression_size_is_int(self):
        """Test that default minimum size is an integer."""
        from stackemic.plugins.middleware import DEFAULT_GZIP_MINIMUM_SIZE

        assert isinstance(DEFAULT_GZIP_MINIMUM_SIZE, int)

    def test_compression_module_exports(self):
        """Test that compression module exports are accessible."""
        from stackemic.plugins.middleware import DEFAULT_GZIP_MINIMUM_SIZE

        assert DEFAULT_GZIP_MINIMUM_SIZE > 0
