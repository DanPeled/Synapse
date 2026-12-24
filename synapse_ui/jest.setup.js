require("@testing-library/jest-dom");

// jsdom does not provide a working TextEncoder/TextDecoder for protobuf wire codecs.
const { TextDecoder, TextEncoder } = require("util");
globalThis.TextEncoder = TextEncoder;
globalThis.TextDecoder = TextDecoder;
