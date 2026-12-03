import { describe, expect, it, vi } from 'vitest';
import { captureScreenAsFile } from './screenCapture';

describe('MessageInput screenCapture', () => {
	it('captures a single frame, stops media tracks, focuses window, and returns PNG File', async () => {
		const stopTrack = vi.fn();
		const drawImage = vi.fn();
		const focusWindow = vi.fn();
		const video: any = {
			srcObject: null,
			videoWidth: 1280,
			videoHeight: 720,
			play: vi.fn().mockResolvedValue(undefined)
		};
		const canvas: any = {
			width: 0,
			height: 0,
			getContext: vi.fn(() => ({ drawImage })),
			toDataURL: vi.fn(() => 'data:image/png;base64,AAAA')
		};

		const file = await captureScreenAsFile({
			getDisplayMedia: vi.fn().mockResolvedValue({
				getTracks: () => [{ stop: stopTrack }]
			} as unknown as MediaStream),
			createVideoElement: () => video,
			createCanvasElement: () => canvas,
			focusWindow,
			fetchBlob: vi.fn().mockResolvedValue(new Blob(['png'], { type: 'image/png' })),
			createFile: (blob, name, type) => new File([blob], name, { type }),
			now: () => 4242
		});

		expect(stopTrack).toHaveBeenCalledTimes(1);
		expect(focusWindow).toHaveBeenCalledTimes(1);
		expect(drawImage).toHaveBeenCalledWith(video, 0, 0, 1280, 720);
		expect(video.srcObject).toBeNull();
		expect(file?.name).toBe('screen-capture-4242.png');
		expect(file?.type).toBe('image/png');
	});

	it('returns null when user cancels screen capture', async () => {
		const file = await captureScreenAsFile({
			getDisplayMedia: vi.fn().mockRejectedValue(new Error('Permission denied')),
			createVideoElement: () => ({} as HTMLVideoElement),
			createCanvasElement: () => ({} as HTMLCanvasElement),
			focusWindow: vi.fn(),
			fetchBlob: vi.fn(),
			createFile: vi.fn()
		});

		expect(file).toBeNull();
	});
});
