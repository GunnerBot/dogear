/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Base URL of the dogear v1 API. No trailing slash. */
  readonly VITE_API_BASE_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
