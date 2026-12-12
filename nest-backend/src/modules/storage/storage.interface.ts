export const STORAGE_PROVIDER = Symbol('STORAGE_PROVIDER');

export interface UploadPrivateRawInput {
  buffer: Buffer;
  publicId: string;
}

export interface UploadPrivateRawResult {
  publicId: string;
  resourceType: 'raw';
  deliveryType: 'authenticated';
  bytes: number;
}

export interface SignedDownloadInput {
  publicId: string;
  ttlSeconds: number;
  attachment?: boolean;
}

export interface StorageProvider {
  uploadPrivateRaw(input: UploadPrivateRawInput): Promise<UploadPrivateRawResult>;
  getSignedDownloadUrl(input: SignedDownloadInput): string;
  getSignedCdnUrl?(input: SignedDownloadInput): string;
  deleteAssets(publicIds: string[]): Promise<void>;
}
