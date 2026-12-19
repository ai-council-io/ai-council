import type { LayoutOptions } from 'cytoscape'

export type LayoutName = 'force' | 'hierarchical' | 'circle'

export const layoutPresets: Record<LayoutName, LayoutOptions> = {
  force: {
    name: 'cose',
    // COSE's continuous simulation can refresh after the canvas has been destroyed.
    animate: 'end',
    animationDuration: 500,
    nodeRepulsion: () => 50000,
    idealEdgeLength: () => 180,
    edgeElasticity: () => 100,
    nodeOverlap: 30,
    gravity: 0.15,
    numIter: 500,
    padding: 50,
  } as LayoutOptions,
  hierarchical: {
    name: 'breadthfirst',
    directed: true,
    spacingFactor: 1.75,
    padding: 50,
    animate: true,
    animationDuration: 500,
  } as LayoutOptions,
  circle: {
    name: 'circle',
    spacingFactor: 1.5,
    padding: 50,
    animate: true,
    animationDuration: 500,
  } as LayoutOptions,
}
