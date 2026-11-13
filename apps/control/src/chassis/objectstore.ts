import { Inject, Injectable } from '@nestjs/common';
import { mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { dirname, join, resolve, sep } from 'node:path';
import { CONFIG, Config } from './config';

/** Object storage. Filesystem implementation for now; MinIO / S3 later behind the same methods. */
@Injectable()
export class ObjectStore {
  private readonly root: string;
  constructor(@Inject(CONFIG) config: Config) {
    this.root = resolve(config.objectDir);
  }

  private path(key: string): string {
    const full = resolve(join(this.root, key));
    if (!full.startsWith(this.root + sep)) throw new Error('invalid object key');
    return full;
  }

  async put(key: string, body: Buffer): Promise<void> {
    const p = this.path(key);
    await mkdir(dirname(p), { recursive: true });
    await writeFile(p, body);
  }

  async remove(key: string): Promise<void> {
    await rm(this.path(key), { force: true });
  }

  get(key: string): Promise<Buffer> {
    return readFile(this.path(key));
  }
}
