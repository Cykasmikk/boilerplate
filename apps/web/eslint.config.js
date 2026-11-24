import { base, boundaries, react } from "@agentic/config/eslint";

export default [
  ...base(import.meta.dirname),
  ...react,
  // The app may use the shared packages through their entry points only.
  boundaries([]),
  {
    files: ["src/features/**"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          patterns: [
            {
              group: ["**/router", "**/main"],
              message: "Features must not depend on the router or the app entry point.",
            },
            {
              group: ["@agentic/*/src/*"],
              message: "Import from the package entry point, not its internals.",
            },
          ],
        },
      ],
    },
  },
];
