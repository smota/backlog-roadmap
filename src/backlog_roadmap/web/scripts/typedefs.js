/**
 * Payload contracts mirrored from src/backlog_roadmap/presentation.py.
 * Bump SCHEMA_VERSION there when a field changes shape.
 *
 * @typedef {{total: number, done: number, ready: number, blocked: number, cycle: number}} BoardSummary
 *
 * @typedef {Object} TaskPayload
 * @property {string} id
 * @property {string} title
 * @property {string} status
 * @property {string[]} labels
 * @property {string|null} priority
 * @property {string} source
 * @property {"done"|"ready"|"blocked"|"cycle"|"other"} state
 * @property {string[]} blocked_by
 *
 * @typedef {{file: string, message: string}} ProblemPayload  file is a base name, never a path
 *
 * @typedef {{eventsUrl: string, board: string, digest: string}} LiveReloadPayload
 *
 * @typedef {Object} BoardPayload
 * @property {number} schema_version
 * @property {BoardSummary} summary
 * @property {TaskPayload[]} tasks
 * @property {string[][]} layers
 * @property {{dependency: string[][], parent: string[][]}} edges
 * @property {string[][]} cycles
 * @property {ProblemPayload[]} problems
 * @property {LiveReloadPayload} [live_reload]  present only in served pages
 */
