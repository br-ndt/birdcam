import { withToken } from './api'

export function withCamera(path, cameraId) {
  const separator = path.includes('?') ? '&' : '?'
  return withToken(`${path}${separator}camera=${encodeURIComponent(cameraId)}`)
}
