import { base, boundaries, react } from "@agentic/config/eslint";

export default [
  ...base(import.meta.dirname),
  ...react,
  // A component library: mixed exports are fine, fast refresh does not apply.
  { rules: { "react-refresh/only-export-components": "off" } },
  boundaries([
    {
      group: ["@agentic/api-client", "@agentic/api-client/*"],
      message: "UI components are presentational and must not know about the API.",
    },
    {
      group: ["@tanstack/*"],
      message: "UI components must not depend on routing or server state.",
    },
  ]),
];
