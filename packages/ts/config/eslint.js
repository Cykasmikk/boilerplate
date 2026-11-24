// Shared ESLint flat config. Every TS package's eslint.config.js composes these.
import js from "@eslint/js";
import prettier from "eslint-config-prettier";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import globals from "globals";
import tseslint from "typescript-eslint";

/**
 * Boundary rules (ADR 0002). `forbidden` is a list of
 * `{ group: string[], message: string }` import patterns the package may not use.
 * @param {{ group: string[], message: string }[]} forbidden
 */
export function boundaries(forbidden) {
  const always = [
    {
      group: ["@agentic/*/src/*", "@agentic/*/src"],
      message: "Import from the package entry point, not its internals.",
    },
    {
      group: ["**/apps/*", "@agentic/web", "@agentic/web/*"],
      message: "Shared packages and apps must never import from a deployable app.",
    },
  ];
  return {
    rules: {
      "no-restricted-imports": ["error", { patterns: [...always, ...forbidden] }],
    },
  };
}

/** @param {string} tsconfigRootDir */
export function base(tsconfigRootDir) {
  return tseslint.config(
    {
      ignores: [
        "dist/**",
        "coverage/**",
        "**/generated/**",
        "**/routeTree.gen.ts",
        "playwright-report/**",
        "test-results/**",
      ],
    },
    js.configs.recommended,
    ...tseslint.configs.recommendedTypeChecked,
    {
      languageOptions: {
        globals: { ...globals.browser, ...globals.node },
        parserOptions: { projectService: true, tsconfigRootDir },
      },
      rules: {
        "@typescript-eslint/no-explicit-any": "error",
        "@typescript-eslint/consistent-type-imports": "error",
        "@typescript-eslint/no-unused-vars": [
          "error",
          { argsIgnorePattern: "^_", varsIgnorePattern: "^_" },
        ],
        "@typescript-eslint/only-throw-error": "off",
        "no-console": ["error", { allow: ["warn", "error"] }],
      },
    },
    {
      files: ["**/*.js", "**/*.mjs", "**/*.cjs"],
      ...tseslint.configs.disableTypeChecked,
    },
    prettier,
  );
}

export const react = [
  reactHooks.configs.flat.recommended,
  {
    plugins: { "react-refresh": reactRefresh },
    rules: {
      "react-refresh/only-export-components": ["warn", { allowConstantExport: true }],
    },
  },
];
