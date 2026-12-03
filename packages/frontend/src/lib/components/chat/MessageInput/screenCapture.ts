export interface ScreenCaptureDeps {
	getDisplayMedia: (constraints: DisplayMediaStreamOptions) => Promise<MediaStream>;
	createVideoElement: () => HTMLVideoElement;
	createCanvasElement: () => HTMLCanvasElement;
	focusWindow: () => void;
	fetchBlob: (dataUrl: string) => Promise<Blob>;
	createFile: (blob: Blob, name: string, type: string) => File;
	now?: () => number;
}

export const captureScreenAsFile = async (deps: ScreenCaptureDeps): Promise<File | null> => {
	try {
		const mediaStream = await deps.getDisplayMedia({
			video: { cursor: 'never' } as MediaTrackConstraints,
			audio: false
		});
		const video = deps.createVideoElement();
		video.srcObject = mediaStream;
		await video.play();

		const canvas = deps.createCanvasElement();
		canvas.width = video.videoWidth;
		canvas.height = video.videoHeight;

		const context = canvas.getContext('2d');
		context?.drawImage(video, 0, 0, canvas.width, canvas.height);

		mediaStream.getTracks().forEach((track) => track.stop());
		deps.focusWindow();

		const imageUrl = canvas.toDataURL('image/png');
		const blob = await deps.fetchBlob(imageUrl);
		const timestamp = (deps.now ?? Date.now)();
		const file = deps.createFile(blob, `screen-capture-${timestamp}.png`, 'image/png');
		video.srcObject = null;
		return file;
	} catch (error) {
		console.error('Error capturing screen:', error);
		return null;
	}
};

export const captureBrowserScreen = async (): Promise<File | null> =>
	captureScreenAsFile({
		getDisplayMedia: (constraints) => navigator.mediaDevices.getDisplayMedia(constraints),
		createVideoElement: () => document.createElement('video'),
		createCanvasElement: () => document.createElement('canvas'),
		focusWindow: () => window.focus(),
		fetchBlob: async (url) => (await fetch(url)).blob(),
		createFile: (blob, name, type) => new File([blob], name, { type })
	});
