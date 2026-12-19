import { useState, useEffect, useCallback, useMemo } from 'react'
import { withToken } from './api'
import { withCamera } from './cameraApi'
import { rotationStyles } from './rotation'
import './App.css'
import logo from './assets/logo.png'
import ClipCard from './ClipCard'
import Pagination from './Pagination'

const POLL_INTERVAL_MS = 10000

function StreamTile({ camera, status, focused, onFocus }) {
  const [aspect, setAspect] = useState(4 / 3)
  const rotation = status?.rotation ?? 0
  const { wrapper, media } = rotationStyles(rotation, aspect)

  return (
    <article className={`stream-tile${focused ? ' focused' : ''}`}>
      <header className="stream-tile-header">
        <div className="stream-name">
          <span className={`live-indicator${status?.stream_online ? '' : ' offline'}`} aria-hidden="true" />
          <h3>{camera.name}</h3>
        </div>
        <span className={`stream-state${status?.recording ? ' recording' : ''}${status?.stream_online ? '' : ' offline'}`}>
          {status?.recording ? 'Recording' : status?.stream_online ? 'Live' : 'Connecting'}
        </span>
      </header>
      <div className="stream-stage" style={wrapper}>
        <img
          className="live"
          style={media}
          src={withToken(camera.stream_url || `/stream.mjpg/${encodeURIComponent(camera.id)}`)}
          alt={`Live view: ${camera.name}`}
          onLoad={(event) => {
            const { naturalWidth, naturalHeight } = event.currentTarget
            if (naturalWidth && naturalHeight) setAspect(naturalWidth / naturalHeight)
          }}
        />
      </div>
      <footer className="stream-tile-footer">
        <span>{focused ? 'Selected camera' : 'Live view'}</span>
        <button className="button button-subtle" onClick={() => onFocus(camera.id)}>
          {focused ? 'Viewing' : 'Focus'}
        </button>
      </footer>
    </article>
  )
}

function favoriteKey(clip, cameras) {
  const cameraId = clip.cameraId || cameras[0]?.id || 'default'
  return `${cameraId}:${clip.name}`
}

export default function App() {
  const [cameras, setCameras] = useState([])
  const [selectedCameraId, setSelectedCameraId] = useState('')
  const [cameraStates, setCameraStates] = useState({})
  const [viewMode, setViewMode] = useState(() => (
    localStorage.getItem('birdcam_view_mode') === 'grid' ? 'grid' : 'single'
  ))
  const [clips, setClips] = useState([])
  const [total, setTotal] = useState(0)
  const [totalPages, setTotalPages] = useState(1)
  const [page, setPage] = useState(() => {
    const parsed = Number.parseInt(new URLSearchParams(window.location.search).get('page') || '1', 10)
    return Number.isFinite(parsed) ? Math.max(1, parsed) : 1
  })
  const [isBatchDeleting, setIsBatchDeleting] = useState(false)
  const [markedForBatchDelete, setMarkedForBatchDelete] = useState(new Set())
  const [showFavoritesOnly, setShowFavoritesOnly] = useState(false)
  const [error, setError] = useState('')
  const [favorites, setFavorites] = useState(() => {
    try {
      const saved = localStorage.getItem('birdcam_favorites')
      const parsed = saved ? JSON.parse(saved) : []
      return Array.isArray(parsed) ? parsed : []
    } catch {
      return []
    }
  })

  const selectedCamera = cameras.find((camera) => camera.id === selectedCameraId) || cameras[0]
  const selectedStatus = selectedCamera ? cameraStates[selectedCamera.id] : undefined

  useEffect(() => {
    localStorage.setItem('birdcam_favorites', JSON.stringify(favorites))
  }, [favorites])

  useEffect(() => {
    localStorage.setItem('birdcam_view_mode', viewMode)
  }, [viewMode])

  const refreshCameraStates = useCallback(async () => {
    if (cameras.length === 0) return
    const results = await Promise.all(cameras.map(async (camera) => {
      const response = await fetch(withCamera('/api/status', camera.id))
      if (!response.ok) throw new Error(`Could not load ${camera.name} status (HTTP ${response.status})`)
      const status = await response.json()
      return [camera.id, { ...status, stream_online: status.stream_online ?? true }]
    }))
    setCameraStates((current) => ({
      ...current,
      ...Object.fromEntries(results),
    }))
  }, [cameras])

  const fetchClips = useCallback(async (pageToFetch) => {
    if (!selectedCameraId || showFavoritesOnly) return
    try {
      const response = await fetch(withCamera(`/api/clips?page=${pageToFetch}`, selectedCameraId))
      if (!response.ok) throw new Error(`Could not load clips (HTTP ${response.status})`)
      const data = await response.json()
      if (pageToFetch > data.total_pages && data.total_pages > 0) {
        setPage(data.total_pages)
        return
      }
      setClips(data.clips)
      setTotal(data.total)
      setTotalPages(Math.max(1, data.total_pages))
      setError('')
    } catch (fetchError) {
      setError(fetchError.message)
    }
  }, [selectedCameraId, showFavoritesOnly])

  useEffect(() => {
    let active = true
    fetch(withToken('/api/cameras'))
      .then((response) => {
        if (response.status === 404) {
          return fetch(withToken('/api/status')).then((legacyResponse) => {
            if (!legacyResponse.ok) {
              throw new Error(`Could not load cameras (HTTP ${response.status})`)
            }
            return legacyResponse.json().then((status) => ({
              cameras: [{ id: 'default', name: status.name || 'Camera', stream_url: '/stream.mjpg' }],
              legacyStatus: status,
            }))
          })
        }
        if (!response.ok) throw new Error(`Could not load cameras (HTTP ${response.status})`)
        return response.json()
      })
      .then((data) => {
        if (!Array.isArray(data.cameras) || data.cameras.length === 0) {
          throw new Error('No cameras are configured.')
        }
        if (!active) return
        setCameras(data.cameras)
        if (data.legacyStatus) {
          setCameraStates({
            default: { ...data.legacyStatus, stream_online: true },
          })
        }
        setSelectedCameraId((current) => data.cameras.some((camera) => camera.id === current)
          ? current
          : data.cameras[0].id)
      })
      .catch((fetchError) => {
        if (active) setError(fetchError.message)
      })
    return () => { active = false }
  }, [])

  useEffect(() => {
    if (!cameras.length) return undefined
    let active = true
    const load = async () => {
      const results = await Promise.all(cameras.map(async (camera) => {
        const response = await fetch(withCamera('/api/status', camera.id))
        if (!response.ok) throw new Error(`Could not load ${camera.name} status (HTTP ${response.status})`)
        const status = await response.json()
        return [camera.id, { ...status, stream_online: status.stream_online ?? true }]
      }))
      if (active) {
        setCameraStates((current) => ({
          ...current,
          ...Object.fromEntries(results),
        }))
        setError('')
      }
    }
    load().catch((fetchError) => setError(fetchError.message))
    const id = setInterval(() => load().catch((fetchError) => setError(fetchError.message)), POLL_INTERVAL_MS)
    return () => {
      active = false
      clearInterval(id)
    }
  }, [cameras])

  useEffect(() => {
    if (!selectedCameraId || showFavoritesOnly) return undefined
    let active = true
    const load = async () => {
      try {
        const response = await fetch(withCamera(`/api/clips?page=${page}`, selectedCameraId))
        if (!response.ok) throw new Error(`Could not load clips (HTTP ${response.status})`)
        const data = await response.json()
        if (!active) return
        if (page > data.total_pages && data.total_pages > 0) {
          setPage(data.total_pages)
          return
        }
        setClips(data.clips)
        setTotal(data.total)
        setTotalPages(Math.max(1, data.total_pages))
        setError('')
      } catch (fetchError) {
        if (active) setError(fetchError.message)
      }
    }
    load()
    const id = setInterval(load, POLL_INTERVAL_MS)
    const query = page === 1 ? '' : `?page=${page}`
    window.history.replaceState(null, '', `/${query}`)
    return () => {
      active = false
      clearInterval(id)
    }
  }, [selectedCameraId, page, showFavoritesOnly])

  const toggleFavorite = useCallback((clip) => {
    if (!selectedCamera) return
    const withCameraId = { ...clip, cameraId: selectedCamera.id }
    const key = favoriteKey(withCameraId, cameras)
    setFavorites((previous) => previous.some((item) => favoriteKey(item, cameras) === key)
      ? previous.filter((item) => favoriteKey(item, cameras) !== key)
      : [...previous, withCameraId])
  }, [selectedCamera, cameras])

  const toggleMarkForBatchDelete = useCallback((name) => {
    setMarkedForBatchDelete((previous) => {
      const next = new Set(previous)
      if (next.has(name)) next.delete(name)
      else next.add(name)
      return next
    })
  }, [])

  const updateCameraState = (cameraId, update) => {
    setCameraStates((current) => ({
      ...current,
      [cameraId]: { ...current[cameraId], ...update },
    }))
  }

  const toggleRecording = async (camera) => {
    const current = cameraStates[camera.id]?.recording_enabled === true
    try {
      const response = await fetch(withCamera('/api/recording', camera.id), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: !current }),
      })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      const data = await response.json()
      updateCameraState(camera.id, { recording_enabled: data.recording_enabled })
      setError('')
    } catch (requestError) {
      setError(`Could not update ${camera.name} recording: ${requestError.message}`)
    }
  }

  const saveRotation = async (camera, value) => {
    updateCameraState(camera.id, { rotation: value })
    try {
      const response = await fetch(withCamera('/api/rotation', camera.id), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ rotation: value }),
      })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      setError('')
    } catch (requestError) {
      setError(`Could not save ${camera.name} rotation: ${requestError.message}`)
      refreshCameraStates().catch((fetchError) => setError(fetchError.message))
    }
  }

  const handleDelete = async (name) => {
    if (!selectedCamera) return
    if (isBatchDeleting) {
      setIsBatchDeleting(false)
      return
    }
    if (!confirm(`Delete ${name}? This cannot be undone.`)) return
    try {
      const response = await fetch(withCamera(`/api/clips/${encodeURIComponent(name)}`, selectedCamera.id), {
        method: 'DELETE',
      })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      const key = `${selectedCamera.id}:${name}`
      setFavorites((previous) => previous.filter((clip) => favoriteKey(clip, cameras) !== key))
      fetchClips(page)
    } catch (requestError) {
      setError(`Failed to delete clip: ${requestError.message}`)
    }
  }

  const deleteClips = async (names, message) => {
    if (!selectedCamera || names.length === 0) return
    if (!confirm(message)) return
    try {
      const response = await fetch(withCamera('/api/clips/batch_delete', selectedCamera.id), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ delete: names }),
      })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      const data = await response.json()
      const deleted = new Set(data.deleted.map((name) => `${selectedCamera.id}:${name}`))
      setFavorites((previous) => previous.filter((clip) => !deleted.has(favoriteKey(clip, cameras))))
      setIsBatchDeleting(false)
      setMarkedForBatchDelete(new Set())
      fetchClips(page)
      return data.deleted.length
    } catch (requestError) {
      setError(`Failed to delete clips: ${requestError.message}`)
      return 0
    }
  }

  const confirmBatchDelete = () => deleteClips(
    Array.from(markedForBatchDelete),
    'Delete all selected clips? This cannot be undone.',
  )

  const deleteNonFavorites = () => {
    const favoriteNames = new Set(favorites.map((clip) => favoriteKey(clip, cameras)))
    const names = clips
      .filter((clip) => !favoriteNames.has(`${selectedCameraId}:${clip.name}`))
      .map((clip) => clip.name)
    return deleteClips(names, 'Delete non-favorited clips on this page? This cannot be undone.')
  }

  const visibleClips = useMemo(() => {
    if (!showFavoritesOnly || !selectedCamera) return clips
    return favorites.filter((clip) => (clip.cameraId || cameras[0]?.id || 'default') === selectedCamera.id)
  }, [showFavoritesOnly, selectedCamera, favorites, cameras, clips])

  const selectedFavoriteNames = new Set(
    favorites
      .filter((clip) => (clip.cameraId || cameras[0]?.id || 'default') === selectedCameraId)
      .map((clip) => clip.name),
  )
  const nonFavoritesOnPage = clips.filter((clip) => !selectedFavoriteNames.has(clip.name)).length
  const multiCamera = cameras.length > 1

  return (
    <div className="app-shell">
      <header className="topbar">
        <a className="brand" href="/" aria-label="Birdcam home">
          <img src={logo} alt="" />
          <span>Birdcam</span>
        </a>
        <div className="topbar-meta">
          <span className="system-dot" />
          <span>{cameras.length || '—'} {cameras.length === 1 ? 'camera' : 'cameras'}</span>
        </div>
      </header>

      <main>
        {error && <div className="notice" role="status">{error}</div>}
        <section className="live-section" aria-labelledby="live-heading">
          <div className="section-heading live-heading">
            <div>
              <p className="eyebrow">MONITORING</p>
              <h1 id="live-heading">Live view</h1>
              <p className="section-description">A clear view of what’s happening right now.</p>
            </div>
            <div className="view-tools">
              {multiCamera && (
                <div className="view-switch" role="group" aria-label="Live view layout">
                  <button
                    className={viewMode === 'single' ? 'selected' : ''}
                    onClick={() => setViewMode('single')}
                    aria-pressed={viewMode === 'single'}
                  >
                    Focus
                  </button>
                  <button
                    className={viewMode === 'grid' ? 'selected' : ''}
                    onClick={() => setViewMode('grid')}
                    aria-pressed={viewMode === 'grid'}
                  >
                    Multi-view
                  </button>
                </div>
              )}
              {viewMode === 'single' && multiCamera && (
                <label className="camera-select-wrap">
                  <span className="sr-only">Choose camera</span>
                  <select
                    className="camera-select"
                    value={selectedCameraId}
                    onChange={(event) => {
                      setSelectedCameraId(event.target.value)
                      setPage(1)
                    }}
                  >
                    {cameras.map((camera) => <option key={camera.id} value={camera.id}>{camera.name}</option>)}
                  </select>
                </label>
              )}
            </div>
          </div>

          {cameras.length === 0 ? (
            <div className="loading-panel">Connecting to cameras…</div>
          ) : (
            <div className={`stream-layout ${viewMode === 'grid' && multiCamera ? 'multi-view' : 'single-view'}`}>
              {(viewMode === 'grid' && multiCamera ? cameras : [selectedCamera]).filter(Boolean).map((camera) => (
                <StreamTile
                  key={camera.id}
                  camera={camera}
                  status={cameraStates[camera.id]}
                  focused={camera.id === selectedCameraId}
                  onFocus={(id) => {
                    setSelectedCameraId(id)
                    setPage(1)
                    setViewMode('single')
                  }}
                />
              ))}
            </div>
          )}

          {selectedCamera && (
            <div className="camera-toolbar">
              <div className="camera-toolbar-title">
                <span className="toolbar-camera-name">{selectedCamera.name}</span>
                <span className="toolbar-caption">Camera controls</span>
              </div>
              <label className="control-field">
                <span>Orientation</span>
                <select
                  value={selectedStatus?.rotation ?? 0}
                  onChange={(event) => saveRotation(selectedCamera, Number(event.target.value))}
                >
                  <option value={0}>0°</option>
                  <option value={90}>90°</option>
                  <option value={180}>180°</option>
                  <option value={270}>270°</option>
                </select>
              </label>
              <button
                className={`button ${selectedStatus?.recording_enabled ? 'button-danger' : 'button-primary'}`}
                onClick={() => toggleRecording(selectedCamera)}
                disabled={!selectedStatus}
              >
                <span className="record-button-dot" />
                {selectedStatus?.recording_enabled ? 'Stop recording' : 'Start recording'}
              </button>
            </div>
          )}
        </section>

        <section className="clips-section" aria-labelledby="clips-heading">
          <div className="section-heading archive-heading">
            <div>
              <p className="eyebrow">MOTION CAPTURES</p>
              <h2 id="clips-heading">{showFavoritesOnly ? 'Favorites' : 'Clip library'}</h2>
              <p className="section-description">
                {selectedCamera?.name || 'Camera'} · {showFavoritesOnly
                  ? `${visibleClips.length} saved favorites`
                  : `${total} ${total === 1 ? 'clip' : 'clips'}`}
              </p>
            </div>
            <div className="archive-actions">
              <button
                className={`button button-subtle${showFavoritesOnly ? ' selected' : ''}`}
                onClick={() => setShowFavoritesOnly((value) => !value)}
              >
                {showFavoritesOnly ? 'All clips' : 'Favorites'}
              </button>
              {!showFavoritesOnly && (
                <button
                  className="button button-subtle"
                  onClick={deleteNonFavorites}
                  disabled={nonFavoritesOnPage === 0}
                >
                  Delete non-favorites
                </button>
              )}
              {!showFavoritesOnly && (
                <button
                  className={`button ${isBatchDeleting ? 'button-danger' : 'button-subtle'}`}
                  onClick={() => {
                    setIsBatchDeleting((value) => !value)
                    setMarkedForBatchDelete(new Set())
                  }}
                >
                  {isBatchDeleting ? 'Cancel selection' : 'Select clips'}
                </button>
              )}
              {isBatchDeleting && (
                <button
                  className="button button-danger"
                  onClick={confirmBatchDelete}
                  disabled={markedForBatchDelete.size === 0}
                >
                  Delete selected ({markedForBatchDelete.size})
                </button>
              )}
            </div>
          </div>

          {!showFavoritesOnly && (
            <div className="archive-pagination">
              <Pagination page={page} totalPages={totalPages} setPage={setPage} />
            </div>
          )}
          {visibleClips.length === 0 ? (
            <div className="empty-panel">
              <span className="empty-icon">◷</span>
              <h3>{showFavoritesOnly ? 'No favorites yet' : 'No clips yet'}</h3>
              <p>{showFavoritesOnly ? 'Save clips with the star button to find them here.' : 'Motion clips from this camera will appear here.'}</p>
            </div>
          ) : (
            <div className="clips-grid">
              {visibleClips.map((clip) => (
                <ClipCard
                  key={`${selectedCameraId}:${clip.name}`}
                  clip={clip}
                  cameraId={selectedCameraId}
                  onDelete={handleDelete}
                  isBatchDeleting={isBatchDeleting}
                  toggleMarkForBatchDelete={toggleMarkForBatchDelete}
                  markedForBatchDelete={markedForBatchDelete.has(clip.name)}
                  isFavorite={selectedFavoriteNames.has(clip.name)}
                  toggleFavorite={toggleFavorite}
                  rotation={selectedStatus?.rotation ?? 0}
                />
              ))}
            </div>
          )}
          {!showFavoritesOnly && (
            <div className="archive-pagination bottom-pagination">
              <Pagination page={page} totalPages={totalPages} setPage={setPage} />
            </div>
          )}
        </section>
      </main>
      <footer className="site-footer">Birdcam <span>·</span> local camera viewer</footer>
    </div>
  )
}
