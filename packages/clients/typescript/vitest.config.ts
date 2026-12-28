import { defineConfig } from 'vitest/config';

export default defineConfig({
  test: {
    environment: 'node',
    include: ['tests/**/*.test.ts'],
    exclude: ['dist/**', 'coverage/**'],
    // Use forked processes to avoid native thread pool crashes in constrained envs
    pool: 'forks',
    maxWorkers: 1,
    coverage: {
      // Measure the source only: some tests load the built files in dist.
      include: ['src/**/*.ts'],
      reporter: ['text', 'lcov'],
      reportsDirectory: 'coverage',
      thresholds: {
        lines: 90,
        statements: 90,
        functions: 90,
        branches: 85,
      },
    }
  }
});
