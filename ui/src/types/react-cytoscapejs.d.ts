declare module 'react-cytoscapejs' {
  import type { Component } from 'react'
  import type cytoscape from 'cytoscape'

  interface CytoscapeComponentProps {
    elements: cytoscape.ElementDefinition[]
    stylesheet?: cytoscape.StylesheetJsonBlock[]
    layout?: cytoscape.LayoutOptions
    cy?: (cy: cytoscape.Core) => void
    className?: string
    id?: string
    zoom?: number
    pan?: cytoscape.Position
    minZoom?: number
    maxZoom?: number
    zoomingEnabled?: boolean
    userZoomingEnabled?: boolean
    panningEnabled?: boolean
    userPanningEnabled?: boolean
    boxSelectionEnabled?: boolean
    autoungrabify?: boolean
    autounselectify?: boolean
    wheelSensitivity?: number
  }

  export default class CytoscapeComponent extends Component<CytoscapeComponentProps> {}
}
