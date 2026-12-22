// Where uploaded files are kept.
//
// ObjectStore is the interface the rest of the app uses: put, get, remove, exists and list. Today the only
// implementation keeps files in a folder on disk. Later a cloud one (Supabase Storage, R2 or S3) can replace it without
// touching any module, because modules only ever call these methods. `list` and `exists` exist for the orphan-file
// sweep (decision D-3p); every reference platform's store offers them.

import { Inject, Injectable } from '@nestjs/common';
import { mkdir, readdir, readFile, rm, stat, writeFile } from 'node:fs/promises';
import { dirname, join, relative, resolve, sep } from 'node:path';
import { CONFIG, Config } from './config';

export abstract class ObjectStore {
  /** Stores the bytes under the key, replacing anything already there. */
  abstract put(key: string, body: Buffer): Promise<void>;
  /** Returns the bytes stored under the key. Fails if there are none. */
  abstract get(key: string): Promise<Buffer>;
  /** Deletes the object. Deleting something that is not there is not an error. */
  abstract remove(key: string): Promise<void>;
  /** True if an object is stored under the key. */
  abstract exists(key: string): Promise<boolean>;
  /** Every object whose key starts with `prefix`, with its size and when it was last written. */
  abstract list(prefix: string): Promise<StoredObject[]>;
}

export interface StoredObject {
  key: string;
  size: number;
  modifiedAt: Date;
}

/** Keeps each object as a file below one root folder. Used for local work and tests. */
@Injectable()
export class LocalDiskObjectStore extends ObjectStore {
  private readonly root: string;

  constructor(@Inject(CONFIG) config: Config) {
    super();
    this.root = resolve(config.objectDir);
  }

  /** Turns a key into a file path, and refuses any key that would point outside the root (for example "../x"). */
  private path(key: string): string {
    const full = resolve(join(this.root, key));
    if (!full.startsWith(this.root + sep)) throw new Error('invalid object key');
    return full;
  }

  async put(key: string, body: Buffer): Promise<void> {
    const file = this.path(key);
    await mkdir(dirname(file), { recursive: true });
    await writeFile(file, body);
  }

  async get(key: string): Promise<Buffer> {
    return readFile(this.path(key));
  }

  async remove(key: string): Promise<void> {
    await rm(this.path(key), { force: true });
  }

  async exists(key: string): Promise<boolean> {
    return stat(this.path(key)).then(
      (s) => s.isFile(),
      () => false,
    );
  }

  async list(prefix: string): Promise<StoredObject[]> {
    // The prefix is a folder in this store (keys look like "t-<org>/<dataset>/<document>").
    const dir = this.path(prefix.replace(/\/+$/, ''));
    const out: StoredObject[] = [];
    const walk = async (d: string): Promise<void> => {
      let entries;
      try {
        entries = await readdir(d, { withFileTypes: true });
      } catch {
        return; // a prefix with nothing stored yet
      }
      for (const e of entries) {
        const full = join(d, e.name);
        if (e.isDirectory()) await walk(full);
        else if (e.isFile()) {
          const s = await stat(full);
          out.push({ key: relative(this.root, full).split(sep).join('/'), size: s.size, modifiedAt: s.mtime });
        }
      }
    };
    await walk(dir);
    return out;
  }
}
