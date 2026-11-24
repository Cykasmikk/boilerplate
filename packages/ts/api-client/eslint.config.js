import { base, boundaries } from "@agentic/config/eslint";

export default [
  ...base(import.meta.dirname),
  boundaries([
    { group: ["@agentic/ui", "@agentic/ui/*"], message: "The API client must stay UI free." },
    { group: ["react", "react-dom"], message: "The API client must stay framework free." },
  ]),
];
