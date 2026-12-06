import { ArgumentsHost, Catch, ExceptionFilter, HttpException, HttpStatus } from '@nestjs/common';
import { STATUS_CODES } from 'node:http';
import { Problem } from './problem';

/** Code used when a plain HTTP error (not one of our Problems) comes through, chosen by its status. */
const GENERIC_CODES: Record<number, string> = {
  400: 'EUR-API-0400',
  401: 'EUR-API-0401',
  403: 'EUR-API-0403',
  404: 'EUR-API-0404',
  409: 'EUR-API-0409',
  412: 'EUR-API-0412',
  422: 'EUR-API-0422',
  429: 'EUR-API-0429',
  503: 'EUR-API-0503',
  504: 'EUR-API-0504',
};

/** Catches every error in the app and answers in the standard RFC 9457 "problem+json" format. */
@Catch()
export class ProblemFilter implements ExceptionFilter {
  catch(exception: unknown, host: ArgumentsHost): void {
    const http = host.switchToHttp();
    const reply = http.getResponse();
    const request = http.getRequest();

    const status =
      exception instanceof HttpException ? exception.getStatus() : HttpStatus.INTERNAL_SERVER_ERROR;
    // An error we did not expect may contain internals (a connection string, a file path).
    // Log it for us, but tell the client nothing beyond "Unexpected error".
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
        // Lets a support engineer find this request in the logs.
        requestId: request.headers?.['x-request-id'],
        ...(exception instanceof Problem && exception.errors ? { errors: exception.errors } : {}),
      });
  }
}
