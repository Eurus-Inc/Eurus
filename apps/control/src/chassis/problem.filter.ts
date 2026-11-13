import { ArgumentsHost, Catch, ExceptionFilter, HttpException, HttpStatus } from '@nestjs/common';
import { STATUS_CODES } from 'node:http';
import { Problem } from './problem';

const GENERIC_CODES: Record<number, string> = {
  400: 'EUR-API-0400',
  401: 'EUR-API-0401',
  403: 'EUR-API-0403',
  404: 'EUR-API-0404',
  409: 'EUR-API-0409',
  412: 'EUR-API-0412',
  413: 'EUR-API-0413',
  415: 'EUR-API-0415',
  422: 'EUR-API-0422',
  429: 'EUR-API-0429',
  503: 'EUR-API-0503',
  504: 'EUR-API-0504',
};

/** Renders every error as RFC 9457 application/problem+json. */
@Catch()
export class ProblemFilter implements ExceptionFilter {
  catch(exception: unknown, host: ArgumentsHost): void {
    const http = host.switchToHttp();
    const reply = http.getResponse();
    const request = http.getRequest();

    const status =
      exception instanceof HttpException ? exception.getStatus() : HttpStatus.INTERNAL_SERVER_ERROR;
    // Never leak internals for unexpected errors.
    const detail = exception instanceof HttpException ? exception.message : 'Unexpected error';
    if (!(exception instanceof HttpException)) console.error(exception);

    const code = exception instanceof Problem ? exception.code : (GENERIC_CODES[status] ?? 'EUR-API-0500');
    reply
      .status(status)
      .header('content-type', 'application/problem+json')
      .send({
        type: 'about:blank',
        title: STATUS_CODES[status] ?? 'Error',
        status,
        detail,
        instance: request.url,
        code,
        requestId: request.headers?.['x-request-id'],
        ...(exception instanceof Problem && exception.errors ? { errors: exception.errors } : {}),
      });
  }
}
