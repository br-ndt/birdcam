import { withCamera } from './cameraApi'
import VideoPlayer from './VideoPlayer'

function ClipCard({ clip, cameraId, onDelete, isBatchDeleting, toggleMarkForBatchDelete, markedForBatchDelete, isFavorite, toggleFavorite, rotation }) {
  return (
    <div className="clip">
      <div className="meta">
        <span>{clip.display_time} <span className="meta-separator">·</span> {clip.size_mb} MB</span>
      </div>
      <VideoPlayer 
        src={withCamera(`/clips/${encodeURIComponent(clip.name)}`, cameraId)}
        clipName={clip.name}
        onDelete={onDelete}
        isBatchDeleting={isBatchDeleting}
        toggleMarkForBatchDelete={toggleMarkForBatchDelete}
        markedForBatchDelete={markedForBatchDelete}
        isFavorite={isFavorite}
        toggleFavorite={() => toggleFavorite(clip)}
        rotation={rotation}
      />
    </div>
  )
}

export default ClipCard