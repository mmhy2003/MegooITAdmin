/**
 * The `Guacamole` namespace. Its types declare it as the module's named exports, while the package's ES build exports
 * it as its default, which is what `loadGuacamole` returns.
 */
export type GuacamoleModule = typeof import("guacamole-common-js");

let loading: Promise<GuacamoleModule> | null = null;

/**
 * guacamole-common-js, imported dynamically so it sits in its own chunk and loads only when the first desktop opens
 * or a desktop recording is replayed. Later calls get the same module.
 */
export function loadGuacamole(): Promise<GuacamoleModule> {
  loading ??= import("guacamole-common-js").then(
    (module) => (module as unknown as { default: GuacamoleModule }).default,
  );
  return loading;
}
