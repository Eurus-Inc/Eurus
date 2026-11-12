/** Describes one module (one MBD service) for the readiness report. */
export interface ModuleInfo {
  name: string;
  mbdService: string;
  prefixes: string[];
  spec: string;
  status: 'skeleton' | 'in_progress' | 'done';
}
