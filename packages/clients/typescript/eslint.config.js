import eslintPluginImportX from 'eslint-plugin-import-x';
import eslintConfigPrettier from 'eslint-config-prettier';
import tsParser from '@typescript-eslint/parser';

export default [
  {
    ignores: ['dist/', 'coverage/']
  },
  {
    files: ['**/*.{ts,tsx,js}'],
    languageOptions: {
      sourceType: 'module',
      ecmaVersion: 2022,
      parser: tsParser
    },
    plugins: {
      'import-x': eslintPluginImportX
    },
    rules: {
      ...eslintConfigPrettier.rules,
      'import-x/no-unresolved': 'off'
    }
  }
];
