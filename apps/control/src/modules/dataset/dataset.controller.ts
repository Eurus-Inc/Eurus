import { Body, Controller, Get, Headers, Inject, Param, Post, Query, Res } from '@nestjs/common';
import { FastifyReply } from 'fastify';
import { CONFIG, Config } from '../../chassis/config';
import { RolesAllowed, Tenant } from '../../chassis/auth';
import { parsePage } from '../../chassis/pagination';
import { invalid, Problem } from '../../chassis/problem';
import { TenantContext } from '../../chassis/tenant-context';
import { parseObject, requireUuid } from '../../chassis/validate';
import { DatasetService, SUPPORTED_MEDIA_TYPES } from './dataset.service';

@Controller('api/v1/datasets')
export class DatasetController {
  constructor(
    @Inject(DatasetService) private readonly service: DatasetService,
    @Inject(CONFIG) private readonly config: Config,
  ) {}

  @Post()
  @RolesAllowed('Admin', 'OrgAdmin', 'DatasetAdmin')
  create(@Tenant() ctx: TenantContext, @Body() body: unknown) {
    const input = parseObject<{ name: string; description?: string }>(body, {
      name: { type: 'string', required: true, min: 1, max: 120 },
      description: { type: 'string', max: 1000 },
    });
    return this.service.createDataset(ctx, input);
  }

  @Get()
  list(@Tenant() ctx: TenantContext, @Query('limit') limit?: string, @Query('cursor') cursor?: string) {
    return this.service.listDatasets(ctx, parsePage(this.config.cursorSecret, 'datasets', limit, cursor));
  }

  @Get(':datasetId')
  get(@Tenant() ctx: TenantContext, @Param('datasetId') id: string) {
    return this.service.getDataset(ctx, requireUuid(id, 'datasetId'));
  }

  /** Slice-1 single-step upload: the raw body is the file, Content-Type is its media type. */
  @Post(':datasetId/documents')
  @RolesAllowed('Admin', 'OrgAdmin', 'DatasetAdmin')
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
    if (!(SUPPORTED_MEDIA_TYPES as readonly string[]).includes(mediaType) || !Buffer.isBuffer(body)) {
      throw new Problem(415, 'EUR-DS-4151', `Unsupported media type "${mediaType}". Supported: ${SUPPORTED_MEDIA_TYPES.join(', ')}`);
    }
    if (!name || name.length > 255) throw invalid('Query parameter "name" (the file name, up to 255 characters) is required');
    if (body.length === 0) throw invalid('The file is empty');
    const result = await this.service.upload(ctx, id, name, mediaType, body);
    reply.code(result.created ? 202 : 200);
    return result.document;
  }

  @Get(':datasetId/documents')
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
}
