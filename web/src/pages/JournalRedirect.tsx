import { Navigate, useLocation } from 'react-router'

export default function JournalRedirect() {
  const { search, hash } = useLocation()
  return <Navigate to={`../anomalies${search}${hash}`} relative="path" replace />
}
