export class ApiError extends Error {
  constructor(message,status=null,code=null){super(message);this.name='ApiError';this.status=status;this.code=code;}
}
