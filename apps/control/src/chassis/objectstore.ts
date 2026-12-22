// Where uploaded files are kept.
//
// ObjectStore is the interface the rest of the app uses: put, get, remove. Today the only implementation keeps files
// in a folder on disk. Later a cloud one (Supabase Storage, R2 or S3) can replace it without touching any module,
// because modules only ever call these three methods.

import { Inject, Injectable } from '@nestjs/common';
import { mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { dirname, join, resolve, sep } from 'node:path';
import { CONFIG, Config } from './config';

export abstract class ObjectStore {
  /** Stores the bytes under the key, replacing anything already there. */
  abstract put(key: string, body: Buffer): Promise<void>;
  /** Returns the bytes stored under the key. Fails if there are none. */
  abstract get(key: string): Promise<Buffer>;
  /** Deletes the object. Deleting something that is not there is not an error. */
  abstract remove(key: string): Promise<void>;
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
}
