import { Body, Controller, Delete, Get, Headers, HttpCode, Inject, Param, Post, Query, Res } from '@nestjs/common';
import { FastifyReply } from 'fastify';
import { CONFIG, Config } from '../../chassis/config';
import { Tenant } from '../../chassis/auth';
import { Permission } from '../../chassis/permissions';
import { parsePage } from '../../chassis/pagination';
import { QueryParams } from '../../chassis/query-params';
import { invalid, Problem } from '../../chassis/problem';
import { TenantContext } from '../../chassis/tenant-context';
import { parseObject, requireUuid } from '../../chassis/validate';
import { DatasetService, SUPPORTED_MEDIA_TYPES } from './dataset.service';
import { cleanFileName, contentMatches, EXTENSIONS, extensionOf } from './file-checks';

// Reading is open to every member of the tenant ('dataset.read', set on the whole controller); changing datasets and
// documents needs 'dataset.write' (see chassis/permissions.ts for which roles have it).
@Controller('api/v1/datasets')
@Permission('dataset.read')
export class DatasetController {
  constructor(
    @Inject(DatasetService) private readonly service: DatasetService,
    @Inject(CONFIG) private readonly config: Config,
  ) {}

  @Post()
  @Permission('dataset.write')
  create(@Tenant() ctx: TenantContext, @Body() body: unknown) {
    const input = parseObject<{ name: string; description?: string }>(body, {
      name: { type: 'string', required: true, min: 1, max: 120 },
      description: { type: 'string', max: 1000 },
    });
    return this.service.createDataset(ctx, input);
  }

  @Get()
  @QueryParams('limit', 'cursor')
  list(@Tenant() ctx: TenantContext, @Query('limit') limit?: string, @Query('cursor') cursor?: string) {
    return this.service.listDatasets(ctx, parsePage(this.config.cursorSecret, 'datasets', limit, cursor));
  }

  @Get(':datasetId')
  get(@Tenant() ctx: TenantContext, @Param('datasetId') id: string) {
    return this.service.getDataset(ctx, requireUuid(id, 'datasetId'));
  }

  @Delete(':datasetId')
  @HttpCode(204)
  @Permission('dataset.write')
  async remove(@Tenant() ctx: TenantContext, @Param('datasetId') id: string) {
    await this.service.deleteDataset(ctx, requireUuid(id, 'datasetId'));
  }

  /** Single-step upload: the raw request body is the file and its Content-Type is the media type. */
  @Post(':datasetId/documents')
  @Permission('dataset.write')
  @QueryParams('name')
  async upload(
    @Tenant() ctx: TenantContext,
    @Param('datasetId') id: string,
    @Query('name') name: string | undefined,
    @Headers('content-type') contentType: string | undefined,
    @Body() body: unknown,
    @Res({ passthrough: true }) reply: FastifyReply,
  ) {
    requireUuid(id, 'datasetId');
    const mediaType = (contentType ?? '').split(';')[0].trim().toLowerCase();
    // A JSON body arrives parsed (not as a Buffer), so it fails this check too: JSON is not an uploadable type.
    if (!(SUPPORTED_MEDIA_TYPES as readonly string[]).includes(mediaType) || !Buffer.isBuffer(body)) {
      throw new Problem(415, 'EUR-DS-4151', `Unsupported media type "${mediaType}". Supported: ${SUPPORTED_MEDIA_TYPES.join(', ')}`);
    }
    const title = cleanFileName(name ?? '');
    if (!title) throw invalid('Query parameter "name" (the file name) is required');
    const ext = extensionOf(title);
    if (ext && !EXTENSIONS[mediaType].includes(ext)) {
      throw new Problem(415, 'EUR-DS-4151', `The name ends in "${ext}", which does not match the media type "${mediaType}"`);
    }
    if (body.length === 0) throw invalid('The file is empty');
    // The header is only a claim; the first bytes must agree with it (D-3c).
    if (!contentMatches(mediaType, body)) {
      throw new Problem(415, 'EUR-DS-4152', `The content does not look like "${mediaType}"`);
    }
    const result = await this.service.upload(ctx, id, title, mediaType, body);
    // 202 when indexing was started (new or retried), 200 when the same file was already there.
    reply.code(result.created ? 202 : 200);
    return result.document;
  }

  @Get(':datasetId/documents')
  @QueryParams('limit', 'cursor')
  listDocuments(
    @Tenant() ctx: TenantContext,
    @Param('datasetId') id: string,
    @Query('limit') limit?: string,
    @Query('cursor') cursor?: string,
  ) {
    return this.service.listDocuments(ctx, requireUuid(id, 'datasetId'), parsePage(this.config.cursorSecret, 'documents', limit, cursor));
  }

  @Get(':datasetId/documents/:documentId')
  getDocument(@Tenant() ctx: TenantContext, @Param('datasetId') id: string, @Param('documentId') docId: string) {
    return this.service.getDocument(ctx, requireUuid(id, 'datasetId'), requireUuid(docId, 'documentId'));
  }

  @Delete(':datasetId/documents/:documentId')
  @HttpCode(204)
  @Permission('dataset.write')
  async removeDocument(@Tenant() ctx: TenantContext, @Param('datasetId') id: string, @Param('documentId') docId: string) {
    await this.service.deleteDocument(ctx, requireUuid(id, 'datasetId'), requireUuid(docId, 'documentId'));
  }
}
